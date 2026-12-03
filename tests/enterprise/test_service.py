"""Enterprise HTTP contracts with local SQLite and deterministic models."""
import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.enterprise.test_harness import COMPLAINT, EXPECTED_HANDOFF, ScriptedParent, task
from tests.enterprise.lab_model import LabParent, SkillLabParent
from tests.phase2d import provider as phase_d


class SlowParent(ScriptedParent):
    async def _agenerate(self, *args, **kwargs):
        await asyncio.sleep(3)
        return self._generate(*args, **kwargs)


class TracedLabParent(LabParent):
    def _generate(self, *args, **kwargs):
        result = super()._generate(*args, **kwargs)
        result.generations[0].message.usage_metadata = {"input_tokens": 8, "output_tokens": 3, "total_tokens": 11}
        return result


@dataclass
class LocalService:
    client: httpx.AsyncClient
    restart: Callable[[], Awaitable[None]]
    try_skill: Callable[[Path], Awaitable[None]]
    model: object
    skill_file: Path | None
    traces: object | None
    retrieved: list[dict]


def write_eval_receipt(case, question, row, events, *, retrieved=(), recovery=None):
    folder = os.getenv("MEWHELP_EVAL_RECEIPTS_DIR")
    if folder:
        path = Path(folder) / f"{case}.json"
        with path.open("x", encoding="utf-8") as stream:
            json.dump({"question": question, "status": row["status"], "result": row.get("result") or {},
                       "tool_events": [data["payload"] for _, name, data in events if name == "tool"],
                       "retrieved": list(retrieved), "recovery": recovery}, stream, ensure_ascii=False, indent=2)


def frames(response):
    events = []
    for frame in response.text.split("\n\n"):
        if frame.startswith("id: "):
            cursor, event, data = frame.splitlines()
            events.append((cursor[4:], event[7:], json.loads(data[6:])))
    return events


async def login(client, username):
    response = await client.post("/api/auth/login", json={
        "username": username, "password": "offline-test-only",
    })
    return {"Authorization": "Bearer " + response.raise_for_status().json()["access_token"]}


@pytest_asyncio.fixture
async def lab(tmp_path, monkeypatch, request):
    if os.getenv("MEWHELP_ENTERPRISE_TEST") != "1":
        pytest.skip("Use the isolated Enterprise test environment")

    from app.api.enterprise import create_app
    from app.config import settings
    from app.core.auth import create_demo_account
    from app.core.enterprise_tracing import TraceSettings
    from app.core.release_identity import build_identity
    from app.db import base
    from app.graph.session_binding import provision
    from app.harness.context_budget import ContextBudget
    from app.harness.service import profile_digest
    from app.harness.skills import SKILL_FILE, load_skill
    from app.harness.store import migrate
    from app.schemas.agent_registry import AgentConfig

    profile = getattr(request, "param", False)
    model_type = SlowParent if profile == "timeout" else ScriptedParent
    tracing_enabled = isinstance(profile, str) and profile.startswith("trace-")
    lab_parent = TracedLabParent if tracing_enabled else LabParent
    model = lab_parent() if profile == "nested" or tracing_enabled else model_type(responses=[
        AIMessage(content="", tool_calls=[task()]), AIMessage(content="HIDDEN PARENT SUMMARY"),
    ])
    skill = skill_file = None
    if profile in {"skills", "skills-context"}:
        model = SkillLabParent()
        skill_file = tmp_path / "SKILL.md"
        skill_file.write_bytes(SKILL_FILE.read_bytes())
        skill = load_skill(skill_file)
    if profile == "context-unknown":
        call = task()
        call["args"]["description"] = "synthetic discarded by RunContext " * 3000
        model = ScriptedParent(responses=[AIMessage(content="", tool_calls=[call])])
    approval = profile is True or profile in {"skills", "skills-context"}
    budget = (ContextBudget() if profile in {"context", "context-unknown", "skills-context"}
              else ContextBudget(1, 1) if profile == "context-limit" else None)
    if profile == "timeout":
        monkeypatch.setattr(settings, "turn_timeout_seconds", 0.5)
    state = tmp_path / "state"
    state.mkdir()
    checkpoint = state / "checkpoints.sqlite"
    monkeypatch.setattr(settings, "checkpointer_db_path", str(checkpoint))
    monkeypatch.setattr(settings, "auth_db_path", str(tmp_path / "auth.sqlite"))
    cfg = AgentConfig.model_validate({k: getattr(settings, k) for k in AgentConfig.model_fields})
    identity = provision(checkpoint, {"revision_id": str(uuid4()), "digest": cfg.digest(),
                                     "build": build_identity()},
                         checkpoint_format="enterprise-v1",
                         profile_digest=profile_digest(model, approval, skill=skill, context_budget=budget))
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'business.sqlite'}")
    monkeypatch.setattr(base, "async_session", async_sessionmaker(engine, expire_on_commit=False))
    async with engine.begin() as conn:
        await conn.exec_driver_sql("CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, "
                                   "status TEXT DEFAULT '进行中', summary TEXT, summary_upto_msg_id INT, "
                                   "layer1_from_msg_id INT, created_at DATETIME, updated_at DATETIME)")
        await conn.exec_driver_sql("CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id INT, "
                                   "role TEXT, content TEXT, tool_calls JSON, tool_call_id TEXT, created_at DATETIME)")
        await conn.exec_driver_sql("CREATE TABLE conversation_bindings (conversation_id INTEGER PRIMARY KEY, "
                                   "owner TEXT, revision_id TEXT, digest TEXT, build TEXT, "
                                   "checkpoint_format TEXT, volume_id TEXT)")
        await migrate(conn)
    for user, role in (("alice", "customer"), ("bob", "customer"), ("operator", "admin"), ("customer_demo", "customer")):
        create_demo_account(user, "offline-test-only", role, path=settings.auth_db_path)

    from app.core import embeddings, llm, rerank
    from app.kb import milvus_client
    from langchain_openai import ChatOpenAI
    from openai import AsyncOpenAI

    fixture_transport = httpx.ASGITransport(app=phase_d.app)

    async def model_response(request):
        if tracing_enabled:
            return await fixture_transport.handle_async_request(request)
        if request.url.path != "/v1/chat/completions":
            return await fixture_transport.handle_async_request(request)
        body = json.loads(request.content)
        choice = body.get("tool_choice")
        if not isinstance(choice, dict) or choice["function"]["name"] != "_Intent":
            return await fixture_transport.handle_async_request(request)
        user_text = next(str(item["content"]) for item in reversed(body["messages"]) if item["role"] == "user")
        intent = "退款退货" if "退款" in user_text else "投诉"
        return httpx.Response(200, json={"id": "offline", "choices": [{"index": 0, "finish_reason": "tool_calls",
            "message": {"role": "assistant", "tool_calls": [{"id": "intent", "type": "function",
            "function": {"name": "_Intent", "arguments": json.dumps({"intent": intent, "confidence": 1})}}]}}]})

    class SyntheticVector:
        def hybrid_search(self, collection, **kwargs):
            if profile == "trace-error":
                raise ValueError("Cannot invoke RPC on closed channel UNEXPORTED_VECTOR_ERROR_PAYLOAD")
            return [[{"id": 1, "distance": 0.99, "entity": {"question": "合成退款规则",
                      "answer": phase_d.MARKER, "section_path": "实验", "content_type": "faq", "category": "退款"}}]]

        def close(self):
            pass

    async with httpx.AsyncClient(transport=httpx.MockTransport(model_response)) as provider:
        def fake_chat(**kwargs):
            return ChatOpenAI(model="offline", base_url="http://127.0.0.1:9/v1", api_key="test", max_retries=0,
                              http_async_client=provider)

        monkeypatch.setattr(llm, "get_chat_model", fake_chat)
        from app.graph import nodes
        monkeypatch.setattr(nodes, "get_chat_model", fake_chat)
        fake_embeddings = AsyncOpenAI(base_url="http://127.0.0.1:9/v1", api_key="test",
                                      http_client=provider, max_retries=0)
        monkeypatch.setattr(embeddings, "_client", lambda: fake_embeddings)
        monkeypatch.setattr(rerank, "_client", lambda: provider)
        monkeypatch.setattr(milvus_client, "MilvusClient", lambda **kwargs: SyntheticVector())
        trace_settings = None
        traces = None
        retrieved = []
        if tracing_enabled:
            from langchain_core.tools import StructuredTool
            from opentelemetry.sdk.trace.export import SimpleSpanProcessor
            from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
            from app.tools import mcp_client
            from app.core import retrieval
            from mcp_servers.logistics_server import query_logistics

            async def discover(*, server_name):
                if server_name == "logistics":
                    return [StructuredTool.from_function(coroutine=query_logistics, name="query_logistics",
                                                         description="Synthetic tracking")]
                return []
            monkeypatch.setattr(mcp_client, "_get_tools_of", discover)
            original_search = retrieval.search_knowledge

            async def observe_retrieval(*args, **kwargs):
                hits = await original_search(*args, **kwargs)
                retrieved.extend({"id": hit["id"], "text": hit["answer"]} for hit in hits)
                return hits

            monkeypatch.setattr(retrieval, "search_knowledge", observe_retrieval)
            trace_settings = TraceSettings(otlp_endpoint=os.getenv("MEWHELP_TEST_OTLP_ENDPOINT"))
            traces = InMemorySpanExporter()

        app = create_app(model, identity=identity, approval=approval, skill=skill, context_budget=budget,
                         trace_settings=trace_settings)
        try:
            async with AsyncExitStack() as runtime:
                async def restart():
                    await runtime.aclose()
                    await runtime.enter_async_context(app.router.lifespan_context(app))
                    if traces is not None:
                        app.state.enterprise_tracing.provider.add_span_processor(SimpleSpanProcessor(traces))

                async def try_skill(path):
                    await runtime.aclose()
                    candidate = create_app(model, identity=identity, approval=approval, skill=load_skill(path),
                                           context_budget=budget)
                    async with candidate.router.lifespan_context(candidate):
                        pass

                await restart()
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://lab") as client:
                    yield LocalService(client, restart, try_skill, model, skill_file, traces, retrieved)
        finally:
            await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("lab", [False, "context"], indirect=True)
async def test_chat_replays_guarded_business_output_only_to_owner(lab):
    lab = lab.client
    owner = await login(lab, "alice")
    other = await login(lab, "bob")
    body = {"message": COMPLAINT, "request_id": str(uuid4())}
    stream = (await lab.post("/api/enterprise/chat", headers=owner, json=body)).raise_for_status()
    assert stream.headers["content-type"].startswith("text/event-stream")
    location = stream.headers["location"]
    events = frames(stream)
    assert "".join(data["payload"]["text"] for _, name, data in events if name == "delta") == EXPECTED_HANDOFF
    assert events[-1][1] == "done"
    assert "HIDDEN PARENT SUMMARY" not in stream.text
    status = (await lab.get(location, headers=owner)).raise_for_status().json()
    assert status["status"] == "completed"
    assert status["result"]["answer"] == EXPECTED_HANDOFF
    assert (await lab.get(location, headers=other)).status_code == 404
    assert (await lab.get(location + "/events", headers=other)).status_code == 404
    assert frames(await lab.post("/api/enterprise/chat", headers=owner, json=body)) == events
    cursor = events[0][0]
    replay = await lab.get(location + "/events", headers={**owner, "Last-Event-ID": cursor})
    assert frames(replay) == events[1:]
    assert (await lab.post("/api/enterprise/chat", headers=owner, json={**body, "message": "changed"})).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("lab,expected,calls", [("context-limit", "failed", 0), ("context-unknown", "unknown", 1)],
                         indirect=["lab"])
async def test_context_limit_preserves_uncertainty_after_dispatch(lab, expected, calls):
    client = lab.client
    owner = await login(client, "alice")
    response = (await client.post("/api/enterprise/chat", headers=owner, json={
        "message": COMPLAINT, "request_id": str(uuid4()),
    })).raise_for_status()
    assert frames(response)[-1][1] == "error"
    status = (await client.get(response.headers["location"], headers=owner)).raise_for_status().json()
    assert status["status"] == expected and status["error"]["code"] == "CONTEXT_LIMIT_EXCEEDED"
    assert lab.model._calls == calls


@pytest.mark.asyncio
@pytest.mark.parametrize("lab,question,operation,status", [
    ("trace-rag", phase_d.QUESTION, "rag.retrieve", "completed"),
    ("trace-mcp", "查询订单3001的物流状态", "mcp.call", "completed"),
    ("trace-error", phase_d.QUESTION, "rag.retrieve", "failed"),
], indirect=["lab"])
async def test_trace_covers_execution_and_suppresses_business_content(lab, question, operation, status):
    account = "customer_demo" if operation == "mcp.call" else "alice"
    owner = await login(lab.client, account)
    response = (await lab.client.post("/api/enterprise/chat", headers=owner, json={
        "message": question, "request_id": str(uuid4()),
    })).raise_for_status()
    row = (await lab.client.get(response.headers["location"], headers=owner)).raise_for_status().json()
    assert row["status"] == status
    spans = lab.traces.get_finished_spans()
    dispatch = next(span for span in spans if span.name == "deepagents.execute")
    business = next(span for span in spans if span.name == "langgraph.subagent")
    leaf = next(span for span in spans if span.name == operation)
    admission = next(span for span in spans if span.attributes.get("http.route") == "/api/enterprise/chat")
    assert leaf.parent.span_id == business.context.span_id
    assert business.parent.span_id == dispatch.context.span_id
    assert dispatch.links[0].context.span_id == admission.context.span_id
    assert dispatch.attributes["mewhelp.run_id"] == row["run_id"]
    assert dispatch.attributes["mewhelp.conversation_id"] == row["conversation_id"]
    assert dispatch.attributes["mewhelp.model_calls"] >= 2
    assert dispatch.attributes["mewhelp.measured_input_tokens"] >= 8
    assert dispatch.attributes["mewhelp.measured_output_tokens"] >= 3
    assert dispatch.end_time > dispatch.start_time
    if status == "failed":
        assert dispatch.attributes["mewhelp.error_code"] == "VECTOR_UNAVAILABLE"
        assert leaf.status.status_code.name == "ERROR"
    serialized = "\n".join(span.to_json() for span in spans)
    for secret in (question, account, "offline-test-only", owner["Authorization"], "UNEXPORTED_VECTOR_ERROR_PAYLOAD"):
        assert secret not in serialized
    if status == "completed":
        case = "logistics" if operation == "mcp.call" else "rag-material"
        write_eval_receipt(case, question, row, frames(response), retrieved=lab.retrieved)


@pytest.mark.asyncio
@pytest.mark.parametrize("lab", [True], indirect=True)
async def test_approval_is_durable_and_only_an_admin_can_consume_it(lab):
    lab = lab.client
    owner = await login(lab, "alice")
    admin = await login(lab, "operator")
    body = {"message": COMPLAINT, "request_id": str(uuid4())}
    response = (await lab.post("/api/enterprise/chat", headers=owner, json=body)).raise_for_status()
    cursor, name, paused = frames(response)[-1]
    assert name == "approval"
    location = response.headers["location"]
    assert (await lab.get(location, headers=owner)).json()["status"] == "paused"
    body = {"run_id": paused["run_id"], "conversation_id": paused["payload"]["conversation_id"],
            "interrupt_id": paused["payload"]["interrupt_id"], "request_id": str(uuid4()),
            "kind": "tool_approval", "decisions": [{"type": "approve"}]}
    assert (await lab.post("/api/enterprise/resume", headers=owner, json=body)).status_code == 403
    approval = await lab.post("/api/enterprise/resume", headers=admin, json=body)
    assert approval.status_code == 202
    assert approval.json() == {"run_id": body["run_id"], "request_id": body["request_id"], "accepted": True}
    assert (await lab.get(location, headers=admin)).status_code == 404
    resumed = await lab.get(location + "/events", headers={**owner, "Last-Event-ID": cursor})
    assert frames(resumed)[-1][1] == "done"
    assert (await lab.post("/api/enterprise/resume", headers=admin, json=body)).json() == approval.json()


@pytest.mark.asyncio
async def test_concurrent_duplicate_chat_has_one_execution_and_one_journal(lab):
    lab = lab.client
    owner = await login(lab, "alice")
    body = {"message": COMPLAINT, "request_id": str(uuid4())}
    responses = await asyncio.gather(*(lab.post("/api/enterprise/chat", headers=owner, json=body) for _ in range(3)))
    assert all(r.status_code == 200 and r.headers["x-run-id"] == responses[0].headers["x-run-id"] for r in responses)
    assert frames(responses[0]) == frames(responses[1]) == frames(responses[2])
    assert sum(kind == "done" for _, kind, _ in frames(responses[0])) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("lab", [True], indirect=True)
async def test_cancel_paused_run_stops_new_resume_without_replacing_the_receipt(lab):
    lab = lab.client
    owner = await login(lab, "alice")
    admin = await login(lab, "operator")
    response = (await lab.post("/api/enterprise/chat", headers=owner, json={
        "message": COMPLAINT, "request_id": str(uuid4()),
    })).raise_for_status()
    location = response.headers["location"]
    _, _, pause = frames(response)[-1]
    body = {"request_id": str(uuid4())}
    cancel = await lab.post(location + "/cancel", headers=owner, json=body)
    assert cancel.status_code == 202 and cancel.json()["status"] == "cancelled"
    assert (await lab.post(location + "/cancel", headers=owner, json=body)).json() == cancel.json()
    failed_resume = await lab.post("/api/enterprise/resume", headers=admin, json={
        "run_id": pause["run_id"], "conversation_id": pause["payload"]["conversation_id"],
        "interrupt_id": pause["payload"]["interrupt_id"], "request_id": str(uuid4()),
        "kind": "tool_approval", "decisions": [{"type": "approve"}],
    })
    assert failed_resume.status_code == 409
    journal = frames(await lab.get(location + "/events", headers=owner))
    assert [name for _, name, _ in journal].count("approval") == 1
    assert all(name != "done" for _, name, _ in journal)


@pytest.mark.asyncio
@pytest.mark.parametrize("lab", ["timeout"], indirect=True)
async def test_timeout_keeps_unknown_receipt_for_duplicate_request(lab):
    lab = lab.client
    owner = await login(lab, "alice")
    body = {"message": COMPLAINT, "request_id": str(uuid4())}
    stream = (await lab.post("/api/enterprise/chat", headers=owner, json=body)).raise_for_status()
    outcome = (await lab.get(stream.headers["location"], headers=owner)).raise_for_status().json()
    assert outcome["status"] == "unknown" and outcome["error"]["code"] == "DEADLINE_EXCEEDED"
    assert frames(stream)[-1][1] == "error"
    assert frames(await lab.post("/api/enterprise/chat", headers=owner, json=body)) == frames(stream)


@pytest.mark.asyncio
async def test_same_build_and_revision_cannot_boot_another_checkpoint_volume(tmp_path, monkeypatch):
    if os.getenv("MEWHELP_ENTERPRISE_TEST") != "1":
        pytest.skip("Use the isolated Enterprise test environment")
    from app.api.enterprise import create_app
    from app.config import settings
    from app.core.release_identity import build_identity
    from app.graph.session_binding import provision
    from app.harness.service import profile_digest
    from app.schemas.agent_registry import AgentConfig

    model = ScriptedParent(responses=[])
    cfg = AgentConfig.model_validate({k: getattr(settings, k) for k in AgentConfig.model_fields})
    receipt = {"revision_id": str(uuid4()), "digest": cfg.digest(), "build": build_identity()}
    profiles = {"checkpoint_format": "enterprise-v1", "profile_digest": profile_digest(model, False)}
    state_a, state_b = tmp_path / "a", tmp_path / "b"
    state_a.mkdir()
    state_b.mkdir()
    identity = provision(state_a / "cp.sqlite", receipt, **profiles)
    provision(state_b / "cp.sqlite", receipt, **profiles)
    monkeypatch.setattr(settings, "checkpointer_db_path", str(state_b / "cp.sqlite"))
    app = create_app(model, identity=identity)
    with pytest.raises(ValueError, match="checkpoint volume identity mismatch"):
        async with app.router.lifespan_context(app):
            pytest.fail("Application accepted the wrong checkpoint volume")


@pytest.mark.asyncio
@pytest.mark.parametrize("lab", ["nested"], indirect=True)
async def test_business_order_interrupt_reopens_and_stays_owner_scoped(lab):
    restart, lab = lab.restart, lab.client
    owner, stranger = await login(lab, "alice"), await login(lab, "bob")
    question = "我要退款，请让我选择订单"
    stream = (await lab.post("/api/enterprise/chat", headers=owner, json={
        "message": question, "request_id": str(uuid4()),
    })).raise_for_status()
    _, kind, data = frames(stream)[-1]
    assert kind == "interrupt", frames(stream)
    payload = data["payload"]
    assert payload["kind"] == "select_order" and payload["orders"]
    await restart()
    command = {"run_id": data["run_id"], "conversation_id": payload["conversation_id"],
               "interrupt_id": payload["interrupt_id"], "kind": "select_order", "order_id": "9999",
               "request_id": str(uuid4())}
    foreign = await lab.post("/api/enterprise/resume", headers=stranger, json=command)
    wrong_order = await lab.post("/api/enterprise/resume", headers=owner, json=command)
    assert foreign.status_code == 404
    assert wrong_order.status_code == 409
    assert (await lab.get(stream.headers["location"], headers=owner)).json()["pause"] == payload
    choice = await lab.post("/api/enterprise/resume", headers=owner,
                            json={**command, "request_id": str(uuid4()), "order_id": "1001"})
    events = frames(choice.raise_for_status())
    assert events[-1][1] == "done", events
    row = (await lab.get(stream.headers["location"], headers=owner)).raise_for_status().json()
    write_eval_receipt("order-resume", question, row, events, recovery={
        "pause_kind": payload["kind"], "reopened": True, "same_run": events[-1][2]["run_id"] == data["run_id"],
        "foreign_resume_status": foreign.status_code, "wrong_order_status": wrong_order.status_code,
    })


@pytest.mark.asyncio
@pytest.mark.parametrize("lab", ["skills", "skills-context"], indirect=True)
async def test_skill_release_and_model_budget_survive_approval_and_order_resume(lab):
    client = lab.client
    owner, stranger, admin = [await login(client, name) for name in ("alice", "bob", "operator")]
    body = {"message": "我要退款，请让我选择订单", "request_id": str(uuid4())}
    assert (await client.post("/api/enterprise/chat", headers=owner, json={
        **body, "owner": "bob", "customer_id": "bob",
    })).status_code == 422
    first = (await client.post("/api/enterprise/chat", headers=owner, json=body)).raise_for_status()
    cursor, kind, event = frames(first)[-1]
    assert kind == "approval"
    assert lab.model._phases == ["read_skill", "delegate"]

    changed = lab.skill_file
    assert changed is not None
    changed.write_bytes(changed.read_bytes() + b"\nChanged for a second release.\n")
    with pytest.raises(ValueError, match="checkpoint volume identity mismatch"):
        await lab.try_skill(changed)
    await lab.restart()

    prefix = {"run_id": event["run_id"], "conversation_id": event["payload"]["conversation_id"]}
    command = {**prefix, "request_id": str(uuid4()), "interrupt_id": event["payload"]["interrupt_id"],
               "kind": "tool_approval", "decisions": [{"type": "approve"}]}
    assert (await client.post("/api/enterprise/resume", headers=owner, json=command)).status_code == 403
    assert (await client.post("/api/enterprise/resume", headers=admin, json=command)).status_code == 202
    second = await client.get(first.headers["location"] + "/events", headers={**owner, "Last-Event-ID": cursor})
    _, kind, event = frames(second.raise_for_status())[-1]
    assert kind == "interrupt" and event["payload"]["kind"] == "select_order"
    assert lab.model._phases == ["read_skill", "delegate"]

    await lab.restart()
    order = {**prefix, "request_id": str(uuid4()), "interrupt_id": event["payload"]["interrupt_id"],
             "kind": "select_order", "order_id": "1001"}
    assert (await client.post("/api/enterprise/resume", headers=stranger, json=order)).status_code == 404
    assert (await client.post("/api/enterprise/resume", headers=owner, json={**order, "order_id": "9999"})).status_code == 409
    final = (await client.post("/api/enterprise/resume", headers=owner, json=order)).raise_for_status()
    assert frames(final)[-1][1] == "done"
    assert lab.model._phases == ["read_skill", "delegate", "todo_1", "todo_2"]
    assert "## 异常处理" not in first.text + second.text + final.text
