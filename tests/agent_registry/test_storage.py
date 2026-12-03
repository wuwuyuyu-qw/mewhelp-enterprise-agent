import asyncio
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db.agent_repository import AgentNotFound, AgentRepository, RevisionConflict
from app.schemas.agent_registry import AgentConfig, CreateRevision, config_diff


async def test_registration_is_concurrent_and_idempotent(repo):
    results = await asyncio.gather(*(repo.register("admin") for _ in range(8)))
    assert all(row == results[0] for row in results)
    assert len(await repo.list_agents()) == 1
    assert results[0]["activation_supported"] is False


async def test_concurrent_versions_and_duplicate_requests(repo, config):
    await repo.register("admin")
    body = CreateRevision(config=config, request_id=uuid4())
    repeated = await asyncio.gather(*(repo.create_revision(body, "admin") for _ in range(8)))
    assert len({r["id"] for r in repeated}) == 1
    rows = await asyncio.gather(*(repo.create_revision(CreateRevision(config=config, request_id=uuid4()), "admin") for _ in range(8)))
    assert sorted(r["version"] for r in rows) == list(range(2, 10))
    with pytest.raises(RevisionConflict):
        await repo.create_revision(CreateRevision(config=AgentConfig(**{**config.model_dump(), "max_agent_steps": 7}), request_id=body.request_id), "admin")
    assert len((await repo.history())["revisions"]) == 9


async def test_immutable_in_database_and_restart(repo, config):
    await repo.register("admin")
    saved = await repo.create_revision(CreateRevision(config=config, request_id=uuid4()), "admin")
    for sql in ("UPDATE agent_config_revisions SET status='draft'", "DELETE FROM agent_config_revisions"):
        with pytest.raises(DBAPIError):
            async with repo.engine.begin() as conn:
                await conn.execute(text(sql))
    await repo.initialize()  # additive migration is repeatable and preserves records
    reopened = AgentRepository(repo.engine.url.render_as_string(hide_password=False),
                               f"test-mysql:3306/{repo.engine.url.database}", test_sqlite=repo.sqlite)
    try:
        assert await reopened.get_revision(saved["id"]) == saved
    finally:
        await reopened.close()


async def test_parent_history_and_diff(repo, config):
    with pytest.raises(AgentNotFound):
        await repo.create_revision(CreateRevision(config=config, request_id=uuid4()), "admin")
    await repo.register("admin")
    first = await repo.create_revision(CreateRevision(config=config, request_id=uuid4()), "admin")
    changed = AgentConfig(**{**config.model_dump(), "max_agent_steps": 7})
    second = await repo.create_revision(CreateRevision(config=changed, request_id=uuid4(), base_revision_id=first["id"]), "admin")
    assert second["version"] == 2 and second["status"] == "draft"
    assert config_diff(config, changed) == [{"field": "max_agent_steps", "before": 6, "after": 7}]
    assert (await repo.history(limit=1))["has_more"]
    assert (await repo.history(before=2))["revisions"] == [first]
    with pytest.raises(AgentNotFound):
        await repo.create_revision(CreateRevision(config=config, request_id=uuid4(), base_revision_id=uuid4()), "admin")
    third = await repo.create_revision(CreateRevision(config=config, request_id=uuid4()), "admin")
    assert third["version"] == 3  # failed transaction did not consume a version


@pytest.mark.parametrize("patch", [{"api_key": "secret"}, {"max_agent_steps": "6"}, {"subquery_split": "false"},
    {"max_agent_steps": True}, {"turn_timeout_seconds": float("nan")}, {"rerank_top_k": 51},
    {"rerank_min_score": 1.01}, {"max_identical_tool_calls": 0}, {"recall_top_k": 0}])
def test_config_rejects_unsafe_or_invalid_values(config, patch):
    with pytest.raises(ValidationError):
        AgentConfig(**{**config.model_dump(), **patch})


def test_digest_is_canonical_and_config_frozen(config):
    assert config.digest() == AgentConfig(**dict(reversed(list(config.model_dump().items())))).digest()
    with pytest.raises(ValidationError):
        config.max_agent_steps = 9
