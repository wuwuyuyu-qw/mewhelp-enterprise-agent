"""Additional admission checks on the disposable Phase 2E business DB and volumes."""
import asyncio
from dataclasses import asdict, replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, StatementError

from app.db import repository
from app.db.base import engine
from app.graph.session_binding import Identity, provision, serve
from probe import A, LOGISTICS, MANIFEST, guard, login, observed, record, stream


async def fixtures(identity):
    async def count():
        async with engine.connect() as conn:
            return await conn.scalar(text("SELECT COUNT(*) FROM conversations"))
    before = await count()
    try:
        await repository.create_conversation("alice", binding={})
    except StatementError:
        pass
    else:
        raise AssertionError("invalid binding committed")
    assert await count() == before

    legacy = await repository.create_conversation("alice")
    stranded = await repository.create_conversation("alice", binding=asdict(identity))
    for statement in ("UPDATE conversation_bindings SET owner=owner WHERE 1=0",
                      "DELETE FROM conversation_bindings WHERE 1=0"):
        try:
            async with engine.begin() as conn:
                await conn.execute(text(statement))
        except DBAPIError as exc:
            assert exc.orig.args[0] == 1142
        else:
            raise AssertionError("business account can modify existing bindings")
    await engine.dispose()
    return legacy, stranded


def volume_checks(label, observed_config):
    from app.config import settings
    receipt = MANIFEST[label]
    config = json.loads(Path(f"/snapshots/{label}-volume.json").read_text())
    with TemporaryDirectory() as root:
        path = Path(root) / "checkpoints.sqlite"
        actual = provision(path, receipt)
        settings.checkpointer_db_path = str(path)
        for key, val in observed_config.items():
            setattr(settings, key, val)
        with serve(path, actual):
            # A second process would acquire its own descriptor to this inode.
            import fcntl
            with path.open("rb") as competing:
                try:
                    fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    raise AssertionError("two writers admitted")
        for mismatch in (Identity(**config), replace(actual, build="0"*64)):
            try:
                with serve(path, mismatch):
                    raise AssertionError("wrong volume or build admitted")
            except ValueError:
                pass
        try:
            provision(path, receipt)
        except ValueError:
            pass
        else:
            raise AssertionError("existing volume was initialized again")


if __name__ == "__main__":
    guard()
    with httpx.Client(base_url=A, timeout=90) as client:
        observed_config = observed(client, "a")["config"]
        identity = Identity(**json.loads(Path("/snapshots/a-volume.json").read_text()))
        legacy, stranded = asyncio.run(fixtures(identity))
        alice = login(client, "alice")
        for cid in (legacy, stranded):
            history = f"api/conversations/{cid}/messages"
            assert client.get(history, headers=alice).raise_for_status().json()["items"] == []
            body = {"conversation_id": cid, "message": LOGISTICS}
            assert client.post("api/agent", headers=alice, json=body).status_code == 409
            _, refused = stream(client, alice, body, success=False)
            assert refused
            assert client.get(history, headers=alice).json()["items"] == []
    volume_checks("a", observed_config)
    record("binding-checks", {"legacy": legacy, "missing_checkpoint": stranded, "execution": "rejected",
                              "atomic_rollback": True, "binding_dml_denied": True, "wrong_volume_and_build_rejected": True,
                              "exclusive_writer": True})
