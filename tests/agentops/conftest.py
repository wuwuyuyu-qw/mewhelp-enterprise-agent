import pytest_asyncio
import os
from sqlalchemy import delete
from sqlalchemy.engine import make_url

from app.db.job_repository import JobRepository
from app.db.job_models import JobControl, JobRun


@pytest_asyncio.fixture
async def repo(tmp_path):
    url = os.environ.get("AGENTOPS_DATABASE_URL") if os.environ.get("AGENTOPS_INTEGRATION") else None
    if os.environ.get("AGENTOPS_INTEGRATION"):
        target = make_url(url or "")
        assert (target.get_backend_name(), target.host, target.port, target.database, target.username) == (
            "mysql", "test-mysql", 3306, "agentops_test", "agentops")
    repository = JobRepository(url or f"sqlite+aiosqlite:///{tmp_path}/jobs.sqlite")
    await repository.initialize()
    if url:
        async with repository.engine.begin() as conn:
            await conn.execute(delete(JobRun))
            await conn.execute(delete(JobControl))
        await repository.initialize()
    yield repository
    await repository.close()
