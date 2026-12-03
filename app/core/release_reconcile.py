import asyncio
import json
import logging
import os
from pathlib import Path
import sys
import tempfile

from pydantic import ValidationError

from app.core.agent_registry import open_repository
from app.core.release_identity import build_identity
from app.db import release_repository as releases
from app.db.agent_repository import AgentNotFound, RevisionConflict

logger = logging.getLogger(__name__)
PROBE = Path(__file__).resolve().parents[2] / "scripts/verify_agent_release.py"


async def launch(work, config):
    message = {key: work[key] for key in ("id", "attempt")} | {"config": config}
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
    with tempfile.TemporaryDirectory(prefix="mewhelp-release-") as directory:
        env.update(TMPDIR=directory, TMP=directory, TEMP=directory, HOME=directory, USERPROFILE=directory)
        child = await asyncio.create_subprocess_exec(sys.executable, "-I", "-B", str(PROBE), cwd=directory, env=env,
                                                     stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.DEVNULL)
        try:
            async with asyncio.timeout(75):
                output, _ = await child.communicate(json.dumps(message).encode())
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
        if child.returncode == 42:
            return "failed", "probe_rejected", None
        if child.returncode != 0 or len(output) > 2048:
            return "unknown", "no_valid_receipt", None
        try:
            receipt = json.loads(output)
        except (ValueError, UnicodeError):
            receipt = None
        return "verified", "isolated_checks_passed", receipt


async def reconcile(repo):
    work = await releases.claim(repo)
    if work is None:
        return
    try:
        revision = await repo.get_revision(work["revision_id"])
        if revision["digest"] != work["digest"] or await asyncio.to_thread(build_identity) != work["build"]:
            outcome = "failed", "preflight_mismatch", None
        else:
            outcome = await launch(work, revision["config"])
    except (AgentNotFound, RevisionConflict, ValidationError):
        outcome = "failed", "revision_invalid", None
    except TimeoutError:
        outcome = "unknown", "probe_timeout", None
    except Exception:
        outcome = "unknown", "validation_interrupted", None
    stored = await releases.finish(repo, work, *outcome)
    logger.info("release=%s reconciliation=%s", work["id"], stored or "fenced")


async def tick():
    repo = await open_repository()
    try:
        await reconcile(repo)
    finally:
        await repo.close()


async def loop(interval):
    while True:
        try:
            await tick()
        except AgentNotFound:
            pass
        except Exception as exc:
            logger.error("release reconciliation unavailable type=%s", type(exc).__name__)
        await asyncio.sleep(interval)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(tick())
