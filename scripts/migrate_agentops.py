"""Add job tables only. Default target is the isolated acceptance database."""
import argparse
import asyncio

from sqlalchemy.engine import make_url

from app.core.job_config import get_settings
from app.db.job_repository import JobRepository


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--isolated", action="store_true", required=True)
    parser.parse_args()
    settings = get_settings()
    url = make_url(settings.database_url)
    if (url.get_backend_name(), url.host, url.port, url.database, url.username) != (
            "mysql", "test-mysql", 3306, "agentops_test", "agentops"):
        raise SystemExit("Refusing migration: expected agentops@test-mysql/agentops_test")
    repo = JobRepository(settings.database_url)
    try:
        await repo.initialize()
        print("AgentOps tables initialized in isolated agentops_test")
    finally:
        await repo.close()


if __name__ == "__main__":
    asyncio.run(main())
