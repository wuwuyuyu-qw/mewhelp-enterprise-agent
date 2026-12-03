"""One Celery delivery is only a hint. SQL claim authorizes one subprocess."""
import asyncio
import contextlib
import logging
import json
import os
from pathlib import Path
import signal
import sys
import time
from uuid import uuid4

from celery import Celery

from app.core.job_config import get_settings
from app.core.job_registry import ENABLED_JOBS, JOBS, REPO_ROOT, spec_digest
from app.db.job_repository import JobRepository
from app.core.job_database import verify_knowledge_access

logger = logging.getLogger(__name__)
LOG_LIMIT = 10 * 1024 * 1024
TAIL_LIMIT = 64 * 1024
TRUNCATED = b"\n[log truncated at 10 MiB]\n"


def create_celery():
    app = Celery("mewhelp_jobs", broker=get_settings().broker_url)
    app.conf.update(task_default_queue="mewhelp_jobs", task_serializer="json", accept_content=["json"],
                    task_ignore_result=True, task_acks_late=False, worker_prefetch_multiplier=1,
                    worker_concurrency=1, broker_connection_retry_on_startup=True,
                    broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 2},
                    task_publish_retry=False)
    return app


celery_app = create_celery()


def log_path(run_id: str, directory: Path) -> Path:
    if len(run_id) != 32 or any(c not in "0123456789abcdef" for c in run_id):
        raise ValueError("invalid run id")
    return directory / f"{run_id}.log"


def tail(run_id, directory):
    path = log_path(run_id, directory)
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - TAIL_LIMIT))
            data = f.read(TAIL_LIMIT)
        text = b"\n".join(data.splitlines()[-400:]).decode("utf-8", errors="replace")
        return text.encode("utf-8")[-TAIL_LIMIT:].decode("utf-8", errors="ignore")
    except FileNotFoundError:
        return ""


def child_environment(database_url):
    # Explicit allowlist: never inherit real provider keys, tracing, or PYTHONPATH.
    keep = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR"}}
    keep.update(PYTHONPATH=str(REPO_ROOT), PYTHONUTF8="1", PYTHONUNBUFFERED="1",
                PYTHONDONTWRITEBYTECODE="1", UV_NO_SYNC="1", UV_OFFLINE="1",
                UV_CACHE_DIR="/tmp/mewhelp-agentops-uv",
                DATABASE_URL=database_url, TEST_DATABASE_URL=database_url,
                CHAT_MODEL="agentops-offline", CHAT_API_KEY="disabled",
                EMBED_API_KEY="disabled", RERANK_API_KEY="disabled",
                CHAT_BASE_URL="http://127.0.0.1:9/v1", EMBED_BASE_URL="http://127.0.0.1:9/v1",
                RERANK_BASE_URL="http://127.0.0.1:9/v1", INTENT_BASE_URL="http://127.0.0.1:9/v1",
                SUMMARY_BASE_URL="http://127.0.0.1:9/v1", INTENT_API_KEY="disabled", SUMMARY_API_KEY="disabled",
                LANGFUSE_PUBLIC_KEY="", LANGFUSE_SECRET_KEY="", LANGFUSE_BASE_URL="",
                LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false",
                POLICY_CATALOG_PATH="", MEWHELP_FIXTURE_PROFILE="demo")
    return keep


async def drain_log(stream, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    written, truncated = 0, False
    with path.open("xb") as f:
        while data := await stream.read(16384):
            room = LOG_LIMIT - len(TRUNCATED) - written
            if room > 0:
                part = data[:room]
                f.write(part)
                written += len(part)
            if len(data) > max(room, 0) and not truncated:
                f.write(TRUNCATED)
                truncated = True
            f.flush()


async def terminate_group(proc, grace):
    # Signal the local supervisor; it owns/reaps descendants across process groups.
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), grace + 4)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        # No unbounded wait: inherited stdout may be held by an uncontained child.


async def execute_run(repo, run_id, settings, *, argv_override=None):
    """argv_override is an internal test seam; never accepted from queue/HTTP."""
    initial = await repo.get(run_id)
    if initial["name"] not in ENABLED_JOBS:
        return  # untrusted/corrupt rows cannot execute
    name, owner = initial["name"], uuid4().hex
    try:
        digest = spec_digest(name)
    except (OSError, ValueError):
        digest = ""  # Missing/unreadable release cannot authorize execution.
    run = await repo.claim(run_id, owner, digest)
    if run is None:
        return
    version = run["version"]
    proc = log_task = pipe_transport = None
    receipt, token = None, uuid4().hex
    status, reason, rc = "failed", "spawn_failed", None
    try:
        if os.name != "posix":
            raise RuntimeError("Worker requires Linux")
        # Do not let pydantic or uv load a developer's .env from the command cwd.
        if (REPO_ROOT / ".env").exists():
            raise RuntimeError("Worker must run from a credential-free image")
        business_url = "mysql+asyncmy://disabled:disabled@127.0.0.1:9/agentops_disabled"
        if name in {"kb-build", "kb-repatch"} and argv_override is None:
            async with asyncio.timeout(5):
                await verify_knowledge_access(settings.knowledge_database_url, settings.knowledge_database_target)
            business_url = settings.knowledge_database_url
        state = await repo.pulse(run_id, owner, version)
        if state is None:
            return
        if state["desired_action"] == "stop":
            await repo.finish(run_id, owner, version, "stopped", "cancelled_before_spawn")
            return
        path = log_path(run_id, settings.log_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise RuntimeError("run log already exists")
        receipt = path.with_suffix(".receipt.json")
        if receipt.exists() or spec_digest(name) != run["spec_digest"]:
            raise RuntimeError("Release changed before execution or receipt already exists")
        read_fd, write_fd = os.pipe()
        stream = asyncio.StreamReader()
        try:
            pipe_transport, _ = await asyncio.get_running_loop().connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(stream), os.fdopen(read_fd, "rb", buffering=0))
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(Path(__file__).with_name("job_supervisor.py")),
                "--receipt", str(receipt.resolve()), "--token", token, "--grace", str(settings.terminate_seconds),
                "--", *(argv_override or JOBS[name].argv), cwd=REPO_ROOT,
                env=child_environment(business_url), stdout=write_fd,
                stderr=asyncio.subprocess.STDOUT, start_new_session=True)
        finally:
            os.close(write_fd)
        log_task = asyncio.create_task(drain_log(stream, path))
        began = time.monotonic()
        while True:
            # Check the observed exit before a later stop request; never relabel an already finished job.
            if proc.returncode is not None:
                rc = proc.returncode
                status, reason = ("ok", "process_exited") if rc == 0 else ("failed", "nonzero_exit")
                break
            async with asyncio.timeout(5):
                state = await repo.pulse(run_id, owner, version, proc.pid)
            if state is None:
                reason = "execution_authority_lost"
                break
            if state["desired_action"] == "stop":
                status, reason = "stopped", "cancelled"
                break
            if time.monotonic() - began >= settings.max_runtime_seconds:
                status, reason = "failed", "runtime_timeout"
                break
            if log_task.done():
                log_task.result()  # fail closed on log write failure
            await asyncio.sleep(settings.heartbeat_seconds)
    except asyncio.CancelledError:
        reason = "worker_shutdown"
        raise
    except Exception as exc:
        reason = "executor_error" if proc else "spawn_failed"
        logger.error("job executor error run=%s type=%s", run_id, type(exc).__name__)
    finally:
        if proc:
            await terminate_group(proc, settings.terminate_seconds)
            try:
                proof = json.loads(receipt.read_text())
                if proof["token"] != token or proof["clean"] is not True:
                    raise ValueError("No clean containment proof")
                rc = proof["returncode"]
                if proof["reason"] == "spawn_failed":
                    status, reason = "failed", "spawn_failed"
                elif reason not in {"runtime_timeout", "executor_error", "worker_shutdown", "execution_authority_lost"}:
                    status, reason = ("stopped", "cancelled") if proof["cancelled"] else (
                        ("ok", "process_exited") if rc == 0 else ("failed", "nonzero_exit"))
            except (OSError, ValueError, KeyError, TypeError):
                status, reason = "unknown", "descendant_cleanup_unproven"
        if log_task:
            try:
                await asyncio.wait_for(log_task, 3)
            except Exception:
                status, reason = "unknown", "log_capture_unproven"
        if pipe_transport:
            pipe_transport.close()  # bounded cleanup even if an escaped process holds stdout open
        # DB failure leaves a durable starting/running record for reconciliation.
        async with asyncio.timeout(5):
            if status == "unknown":
                await repo.uncertain(run_id, owner, version, reason)
            else:
                await repo.finish(run_id, owner, version, status, reason, rc)


@celery_app.task(name="mewhelp.execute_job", acks_late=False, max_retries=0)
def execute_job(run_id: str):
    async def invoke():
        settings = get_settings()
        repo = JobRepository(settings.database_url)
        try:
            await execute_run(repo, run_id, settings)
        finally:
            await repo.close()
    asyncio.run(invoke())
