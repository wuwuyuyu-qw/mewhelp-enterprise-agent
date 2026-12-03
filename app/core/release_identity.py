import hashlib
import json
from importlib.metadata import version
from pathlib import Path
import sys
from uuid import UUID


def build_identity():
    root = Path(__file__).resolve().parents[2]
    inputs = [root / "pyproject.toml", root / "uv.lock", root / "scripts/verify_agent_release.py"]
    inputs.extend((root / "app").rglob("*.py"))
    manifest = {}
    for path in sorted(inputs):
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("invalid build input")
        manifest[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    packages = {name: version(name) for name in ("langgraph", "langgraph-checkpoint-sqlite", "langchain-core", "pydantic", "pydantic-settings")}
    return hashlib.sha256(json.dumps([sys.version_info[:3], packages, manifest], sort_keys=True).encode()).hexdigest()


def verified(work, receipt):
    if not isinstance(receipt, dict):
        return False
    required = {"attempt": work["attempt"], "release_id": work["id"], "observed_digest": work["digest"],
                "observed_build": work["build"], "scope": "isolated_rehearsal"}
    try:
        instance = UUID(receipt["instance_id"])
    except (KeyError, ValueError, TypeError, AttributeError):
        return False
    return (set(receipt) == set(required) | {"instance_id", "checkpoint_roundtrip", "fake_route_checked"}
            and instance.version == 4 and str(instance) == receipt["instance_id"]
            and all(receipt[key] == value for key, value in required.items())
            and receipt["checkpoint_roundtrip"] is True and receipt["fake_route_checked"] is True)
