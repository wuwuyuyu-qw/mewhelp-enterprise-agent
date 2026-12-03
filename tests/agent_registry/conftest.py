import os
import pytest
from app.db.agent_repository import AgentRepository
from app.schemas.agent_registry import AgentConfig


@pytest.fixture
def config():
    return AgentConfig(max_agent_steps=6, turn_timeout_seconds=120, max_task_tool_calls=12,
                       max_identical_tool_calls=2, task_context_tokens=800, recall_top_k=50,
                       rerank_top_k=10, rerank_min_score=0.3, subquery_split=True,
                       evidence_confidence_threshold=0.3)


@pytest.fixture
async def repo(tmp_path, request):
    if os.environ.get("REGISTRY_TEST_MYSQL"):
        # Fresh dedicated schema per test, within the isolated test server only.
        from uuid import uuid4
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy import text
        prefix = "agentops_rehearsal_" if getattr(request, "param", None) == "rehearsal" else "agentops_registry_"
        schema = prefix + uuid4().hex
        root = create_async_engine("mysql+asyncmy://root:isolated-root-only@test-mysql:3306/agentops_test")
        async with root.begin() as conn:
            # Test server only: permit a schema-scoped migrator to create triggers
            # with MySQL 8.4 binary logging enabled; no global grant to the app.
            await conn.execute(text("SET GLOBAL log_bin_trust_function_creators = 1"))
            await conn.execute(text(f"CREATE DATABASE {schema}"))
            await conn.execute(text("CREATE USER IF NOT EXISTS 'registry_migrate'@'%' IDENTIFIED BY 'isolated-migrate-only'"))
            await conn.execute(text(f"GRANT ALL ON {schema}.* TO 'registry_migrate'@'%'"))
        await root.dispose()
        repository = AgentRepository(f"mysql+asyncmy://registry_migrate:isolated-migrate-only@test-mysql:3306/{schema}",
                                     f"test-mysql:3306/{schema}")
    else:
        repository = AgentRepository(f"sqlite+aiosqlite:///{tmp_path}/registry.sqlite", test_sqlite=True)
    await repository.initialize()
    yield repository
    await repository.close()
