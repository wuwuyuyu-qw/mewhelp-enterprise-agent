import asyncio
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core import agent_registry
from app.core.job_database import UnsafeJobDatabase
from app.schemas.agent_registry import CreateRevision

pytestmark = pytest.mark.skipif(not os.environ.get("REGISTRY_TEST_MYSQL"), reason="requires disposable test-mysql")


async def test_migration_cli_preserves_revisions_and_unrelated_tables(repo, config):
    await repo.register("admin")
    revision = await repo.create_revision(CreateRevision(config=config, request_id=uuid4()), "admin")
    async with repo.engine.begin() as conn:
        await conn.execute(text("CREATE TABLE unrelated_sentinel (id INT PRIMARY KEY)"))
        await conn.execute(text("INSERT INTO unrelated_sentinel VALUES (42)"))
    env = dict(os.environ, AGENT_REGISTRY_DATABASE_URL=repo.engine.url.render_as_string(hide_password=False),
               AGENT_REGISTRY_DATABASE_TARGET=f"test-mysql:3306/{repo.engine.url.database}")
    command = [sys.executable, "-B", str(Path(__file__).resolve().parents[2] / "scripts/migrate_agent_registry.py"), "--confirm-target"]
    for _ in range(2):
        result = await asyncio.to_thread(subprocess.run, command+[env["AGENT_REGISTRY_DATABASE_TARGET"]],
                                         env=env, capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stderr
    refused = await asyncio.to_thread(subprocess.run, command+["test-mysql:3306/mewhelp"],
                                      env=env, capture_output=True, text=True, timeout=15)
    assert refused.returncode != 0 and "isolated-migrate-only" not in refused.stderr
    assert await repo.get_revision(revision["id"]) == revision
    async with repo.engine.connect() as conn:
        assert await conn.scalar(text("SELECT id FROM unrelated_sentinel")) == 42


async def test_actual_runtime_grants_forbid_mutation_and_cross_schema(repo, config, monkeypatch):
    schema, user = repo.engine.url.database, "reg_"+uuid4().hex[:20]
    root = create_async_engine("mysql+asyncmy://root:isolated-root-only@test-mysql:3306/agentops_test")
    try:
        async with root.begin() as conn:
            await conn.execute(text(f"CREATE USER '{user}'@'%' IDENTIFIED BY 'isolated-runtime-only'"))
            await conn.execute(text(f"GRANT SELECT, INSERT, UPDATE ON {schema}.agent_definitions TO '{user}'@'%'"))
            await conn.execute(text(f"GRANT SELECT, INSERT ON {schema}.agent_config_revisions TO '{user}'@'%'"))
            await conn.execute(text("CREATE TABLE IF NOT EXISTS forbidden_sentinel (id INT PRIMARY KEY)"))
        monkeypatch.setenv("AGENT_REGISTRY_DATABASE_URL", f"mysql+asyncmy://{user}:isolated-runtime-only@test-mysql:3306/{schema}")
        monkeypatch.setenv("AGENT_REGISTRY_DATABASE_TARGET", f"test-mysql:3306/{schema}")
        runtime = await agent_registry.open_repository()
        try:
            await runtime.register("admin")
            saved = await runtime.create_revision(CreateRevision(config=config, request_id=uuid4()), "admin")
            for command in ["UPDATE agent_config_revisions SET version=77", "DELETE FROM agent_config_revisions",
                            "INSERT INTO agentops_test.forbidden_sentinel VALUES (1)",
                            "SELECT * FROM agentops_test.forbidden_sentinel", "CREATE TABLE forbidden_ddl (id INT)"]:
                with pytest.raises(DBAPIError):
                    async with runtime.engine.begin() as conn:
                        await conn.execute(text(command))
            assert await runtime.get_revision(saved["id"]) == saved
        finally:
            await runtime.close()
        # A later accidental grant causes the next API connection to fail closed.
        async with root.begin() as conn:
            await conn.execute(text(f"GRANT SELECT ON agentops_test.forbidden_sentinel TO '{user}'@'%'"))
        with pytest.raises(UnsafeJobDatabase):
            await agent_registry.open_repository()
    finally:
        await root.dispose()
