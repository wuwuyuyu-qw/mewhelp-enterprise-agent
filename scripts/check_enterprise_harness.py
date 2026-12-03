"""Run the Enterprise tests in an empty directory with synthetic settings."""
import os
import subprocess
import sys
from tempfile import TemporaryDirectory

from check_agent_core import ROOT, _environment


def main() -> int:
    tests = ROOT / "tests/enterprise"
    env = _environment() | {
        "MEWHELP_ENTERPRISE_TEST": "1",
        "LANGSMITH_TRACING": "false",
        "LANGCHAIN_TRACING_V2": "false",
        "MILVUS_URI": "http://127.0.0.1:9",
        "SKIP_COREF_WITHOUT_HISTORY": "true",
        "SUBQUERY_SPLIT": "false",
        "MODEL_CONTEXT_WINDOW": "131072",
    }
    env.update({key: os.environ[key] for key in ("MEWHELP_TEST_OTLP_ENDPOINT", "MEWHELP_EVAL_RECEIPTS_DIR")
                if key in os.environ})
    with TemporaryDirectory(prefix="mewhelp-enterprise-") as cwd:
        return subprocess.call(
            [sys.executable, "-B", "-m", "pytest", "-q", "-s", "-p", "pytest_asyncio.plugin",
             "-p", "no:cacheprovider", "--confcutdir", str(tests), str(tests), *sys.argv[1:]],
            cwd=cwd, env=env,
        )


if __name__ == "__main__":
    raise SystemExit(main())
