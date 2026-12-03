"""Isolated registry tests; no inherited credentials or business test fixtures."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

from check_agent_core import _environment

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mysql", action="store_true")
    args = parser.parse_args()
    env = _environment()
    if args.mysql:
        # Fixed address on an internal test network, no user-supplied URL.
        env["REGISTRY_TEST_MYSQL"] = "1"
    with tempfile.TemporaryDirectory(prefix="mewhelp-registry-") as cwd:
        return subprocess.call([sys.executable, "-B", "-m", "pytest", str(ROOT / "tests/agent_registry"),
                                "--confcutdir", str(ROOT / "tests/agent_registry"), "-q",
                                "-p", "pytest_asyncio.plugin", "-p", "no:cacheprovider"], cwd=cwd, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
