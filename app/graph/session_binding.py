"""Process-local admission identity for explicitly provisioned business runtimes."""
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import UUID, uuid4


class BindingConflict(Exception):
    message = "此会话无法在当前版本继续，请使用原实例或新开会话"


@dataclass(frozen=True)
class Identity:
    revision_id: str
    digest: str
    build: str
    checkpoint_format: str
    volume_id: str

    def metadata(self):
        return {"binding_" + key: value for key, value in asdict(self).items()}


@dataclass(frozen=True)
class Instance:
    identity: Identity
    instance_id: str


current: Instance | None = None


def _volume_manifest(identity: Identity, profile_digest: str | None) -> dict:
    if identity.checkpoint_format == "business-v1" and profile_digest is None:
        return asdict(identity)
    if identity.checkpoint_format == "enterprise-v1" and re.fullmatch("[0-9a-f]{64}", profile_digest or ""):
        return {**asdict(identity), "profile_digest": profile_digest}
    raise ValueError("unsupported checkpoint format or profile")


def provision(path: Path, receipt: dict, *, checkpoint_format: str = "business-v1",
              profile_digest: str | None = None) -> Identity:
    """Explicit migration on a new, empty volume. Never adopt an existing SQLite file."""
    if any(path.parent.iterdir()):
        raise ValueError("checkpoint volume must be empty")
    identity = Identity(receipt["revision_id"], receipt["digest"], receipt["build"],
                        checkpoint_format, str(uuid4()))
    manifest = _volume_manifest(identity, profile_digest)
    with path.open("xb"):
        pass
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE runtime_identity (identity TEXT NOT NULL)")
        conn.execute("INSERT INTO runtime_identity VALUES (?)", (json.dumps(manifest),))
    return identity


@contextmanager
def serve(path: Path, identity: Identity, *, checkpoint_format: str = "business-v1",
          profile_digest: str | None = None):
    import fcntl
    from app.config import settings
    from app.core.release_identity import build_identity
    from app.schemas.agent_registry import AgentConfig

    global current
    config = AgentConfig.model_validate({k: getattr(settings, k) for k in AgentConfig.model_fields})
    if (current is not None or Path(settings.checkpointer_db_path) != path or path.resolve() != path
            or config.digest() != identity.digest or build_identity() != identity.build
            or identity.checkpoint_format != checkpoint_format or UUID(identity.volume_id).version != 4):
        raise ValueError("runtime identity mismatch")
    manifest = _volume_manifest(identity, profile_digest)
    # All admitted sessions on this volume have exactly one serving process. An OS
    # lock survives request cancellation and is released on process death.
    with path.open("rb") as locked:
        fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute("SELECT identity FROM runtime_identity").fetchall()
        if (len(rows) != 1 or json.loads(rows[0][0]) != manifest
                or not os.path.samestat(os.fstat(locked.fileno()), path.stat())):
            raise ValueError("checkpoint volume identity mismatch")
        current = Instance(identity, str(uuid4()))
        try:
            yield current
        finally:
            current = None
