import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import update

from app.core import release_reconcile as controller
from app.core.release_identity import build_identity
from app.db import release_repository as releases
from app.db.agent_models import AgentRelease
from app.db.agent_repository import RevisionConflict
from app.schemas.agent_registry import CreateRevision


@pytest.fixture
async def draft(repo, config):
    await repo.register("operator")
    changed = config.model_copy(update={"max_agent_steps": 3})
    return await repo.create_revision(CreateRevision(config=changed, request_id=uuid4()), "operator")


async def test_isolated_graph_receipt_rollback_and_serving_untouched(repo, draft, monkeypatch, tmp_path):
    from app.config import settings
    from app.graph import runtime
    from langchain_core.messages import HumanMessage
    monkeypatch.setattr(settings, "checkpointer_db_path", str(tmp_path / "serving-test.sqlite"))
    build = await asyncio.to_thread(build_identity)
    first = await releases.submit(repo, draft["id"], str(uuid4()), "operator", build)
    assert first["status"] == "intent" and first["evidence"] is None
    await runtime.init_graph()
    try:
        async with runtime._conversation_guard(123):
            thread = {"configurable": {"thread_id": "123"}}
            original = (settings.max_agent_steps, settings.checkpointer_db_path, runtime.get_graph(), runtime.runtime_overview())
            await runtime.get_graph().ainvoke({"messages": [HumanMessage(content="local session")],
                                              "task_context": {"cancelled": True}}, thread)
            snapshot = await runtime.get_graph().aget_state(thread)
            await controller.reconcile(repo)
            assert original == (settings.max_agent_steps, settings.checkpointer_db_path, runtime.get_graph(), runtime.runtime_overview())
            assert (await runtime.get_graph().aget_state(thread)).config == snapshot.config
    finally:
        await runtime.close_graph()
    result = await releases.get(repo, first["id"])
    assert result["status"] == "verified", result["reason"]
    assert not result["serving_applied"] and result["evidence"]["observed_digest"] == draft["digest"]
    assert result["evidence"]["observed_build"] == build
    rollback = await releases.submit(repo, draft["id"], str(uuid4()), "operator", build, first["id"])
    assert rollback["id"] != first["id"] and rollback["status"] == "intent" and rollback["evidence"] is None
    assert await releases.get(repo, first["id"]) == result
    assert await repo.get_revision(draft["id"]) == draft


async def test_concurrent_requests_and_claim_fencing(repo, draft):
    key = str(uuid4())
    async def submit(key):
        return await releases.submit(repo, draft["id"], key, "operator", "a"*64)
    duplicate = await asyncio.gather(*(submit(key) for _ in range(5)))
    assert len({row["id"] for row in duplicate}) == 1
    with pytest.raises(RevisionConflict):
        await submit(str(uuid4()))
    with pytest.raises(RevisionConflict):
        await releases.submit(repo, str(uuid4()), key, "operator", "a"*64)
    claimed = [work for work in await asyncio.gather(*(releases.claim(repo) for _ in range(4))) if work]
    assert len(claimed) == 1
    work = claimed[0]
    assert not await releases.finish(repo, work | {"attempt": str(uuid4())}, "failed", "probe_rejected")
    async with repo.engine.begin() as conn:
        await conn.execute(update(AgentRelease).where(AgentRelease.id == work["id"]).values(deadline=0))
    assert await releases.claim(repo) is None
    assert (await releases.get(repo, work["id"]))["status"] == "unknown"
    assert not await releases.finish(repo, work, "verified", "isolated_checks_passed", {})
    assert (await submit(key))["status"] == "unknown"
    assert (await submit(str(uuid4())))["status"] == "intent"


@pytest.mark.parametrize("missing", ["observed_build", "observed_digest", "attempt", "release_id", "instance_id", "checkpoint_roundtrip", "fake_route_checked", "scope", "extra"])
async def test_mismatched_receipt_cannot_verify(repo, draft, missing):
    await releases.submit(repo, draft["id"], str(uuid4()), "operator", "a"*64)
    work = await releases.claim(repo)
    receipt = dict(observed_build=work["build"], observed_digest=work["digest"], attempt=work["attempt"],
                   release_id=work["id"], instance_id=str(uuid4()), checkpoint_roundtrip=True,
                   fake_route_checked=True, scope="isolated_rehearsal")
    receipt[missing] = "unexpected"
    await releases.finish(repo, work, "verified", "isolated_checks_passed", receipt)
    saved = await releases.get(repo, work["id"])
    assert saved["status"] == "unknown" and saved["evidence"] is None


async def test_incompatible_and_unverified_rollback_refused(repo, config, draft):
    invalid = await repo.create_revision(CreateRevision(config=config.model_copy(update={"turn_timeout_seconds": 0.0}),
                                                        request_id=uuid4()), "operator")
    for target, rollback in ((invalid["id"], None), (draft["id"], str(uuid4()))):
        with pytest.raises(RevisionConflict):
            await releases.submit(repo, target, str(uuid4()), "operator", "a"*64, rollback)
    assert not await releases.history(repo, 20)


async def test_real_nonzero_child_exit_is_unknown(repo, draft, monkeypatch, tmp_path):
    script = tmp_path / "exit_probe.py"
    script.write_text("import os\nos._exit(7)\n")
    monkeypatch.setattr(controller, "PROBE", script)
    monkeypatch.setattr(controller, "build_identity", lambda: "a"*64)
    row = await releases.submit(repo, draft["id"], str(uuid4()), "operator", "a"*64)
    await controller.reconcile(repo)
    saved = await releases.get(repo, row["id"])
    assert (saved["status"], saved["reason"], saved["evidence"]) == ("unknown", "no_valid_receipt", None)


@pytest.mark.parametrize("case,expected", [("build_drift", "failed"), ("timeout", "unknown"), ("expired_intent", "failed")])
async def test_recovery_outcomes(repo, draft, monkeypatch, case, expected):
    monkeypatch.setattr(controller, "build_identity", lambda: ("b" if case=="build_drift" else "a")*64)
    async def probe(*args):
        assert case == "timeout"
        raise TimeoutError()
    monkeypatch.setattr(controller, "launch", probe)
    row = await releases.submit(repo, draft["id"], str(uuid4()), "operator", "a"*64)
    if case == "expired_intent":
        async with repo.engine.begin() as conn:
            await conn.execute(update(AgentRelease).where(AgentRelease.id==row["id"]).values(deadline=0))
    await controller.reconcile(repo)
    saved = await releases.get(repo, row["id"])
    assert saved["status"] == expected and not saved["evidence"]
