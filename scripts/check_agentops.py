"""Run selected AgentOps tests with synthetic settings, never the developer .env."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from sqlalchemy.engine import make_url

from check_agent_core import _environment

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--integration", action="store_true")
    parser.add_argument("--management", action="store_true", help="existing management API regressions; isolated MySQL only")
    args = parser.parse_args()
    if args.management and not args.integration:
        parser.error("--management requires --integration")
    env = _environment()
    env["AGENTOPS_DATABASE_URL"] = ""
    if args.integration:
        url = os.environ.get("AGENTOPS_DATABASE_URL", "")
        target = make_url(url)
        if (target.get_backend_name(), target.host, target.port, target.database, target.username) != (
                "mysql", "test-mysql", 3306, "agentops_test", "agentops"):
            raise SystemExit("Integration tests require dedicated test-mysql/agentops_test")
        env.update(AGENTOPS_DATABASE_URL=url, DATABASE_URL=url, TEST_DATABASE_URL=url,
                   AGENTOPS_DATABASE_TARGET="test-mysql:3306/agentops_test",
                   AGENTOPS_KNOWLEDGE_DATABASE_URL="mysql+asyncmy://test_writer:isolated-writer-only@test-mysql:3306/agentops_test",
                   AGENTOPS_KNOWLEDGE_DATABASE_TARGET="test-mysql:3306/agentops_test",
                   AGENTOPS_BROKER_URL="redis://test-redis:6379/0", AGENTOPS_INTEGRATION="1")
    selected = [str(ROOT / "tests/agentops"), str(ROOT / "tests/test_jobs_api.py")]
    if args.management:
        selected.extend(str(ROOT / f"tests/test_{name}_api.py") for name in ("admin", "kb", "rageval", "observability"))
    command = [sys.executable, "-B", "-m", "pytest", *selected, "-q", "-p", "pytest_asyncio.plugin", "-p", "no:cacheprovider"]
    with tempfile.TemporaryDirectory(prefix="mewhelp-agentops-test-") as cwd:
        return subprocess.call(command, env=env, cwd=cwd)


if __name__ == "__main__":
    raise SystemExit(main())
