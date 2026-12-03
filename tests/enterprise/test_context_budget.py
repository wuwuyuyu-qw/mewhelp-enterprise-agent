"""Exercise the model-facing context and durable budget through the real Harness."""
from copy import deepcopy
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pydantic import PrivateAttr

from tests.enterprise.test_harness import OWNER, ScriptedParent, services, task  # noqa: F401
from tests.phase2d import provider


class CapturingParent(ScriptedParent):
    _inputs: list = PrivateAttr(default_factory=list)

    def _generate(self, messages, *args, **kwargs):
        self._inputs.append(deepcopy(messages))
        return super()._generate(messages, *args, **kwargs)


@pytest.mark.asyncio
async def test_large_chinese_input_stops_before_model(services):
    from app.harness.business_adapter import RunContext
    from app.harness.context_budget import ContextBudget, ContextLimitExceeded
    from app.harness.factory import build_harness

    message = "合成客服问题" * 3000
    parent = CapturingParent(responses=[])
    graph = build_harness(parent, context_budget=ContextBudget())
    with pytest.raises(ContextLimitExceeded) as error:
        await graph.ainvoke({"messages": [HumanMessage(message)]}, context=RunContext(OWNER, 17, message, 1))
    assert not error.value.after_delegation
    assert parent._inputs == services.rows == []


@pytest.mark.asyncio
async def test_parent_sees_short_citation_but_checkpoint_keeps_full_result(services):
    from app.harness.business_adapter import RunContext
    from app.harness.context_budget import ContextBudget
    from app.harness.factory import build_harness
    from app.harness.skills import SKILL_PATH, load_skill

    services.vector_extra = "fixture-content " * 3000
    skill = load_skill()
    reader = {"name": "read_file", "id": "read", "args": {"file_path": SKILL_PATH}}
    saver = InMemorySaver()
    parent = CapturingParent(responses=[AIMessage(content="", tool_calls=[reader, task()]), AIMessage(content="Done")])
    graph = build_harness(parent, checkpointer=saver, context_budget=ContextBudget(), skill=skill)
    config = {"configurable": {"thread_id": "synthetic-citations"}}
    request = RunContext(OWNER, 17, provider.QUESTION, 1)
    result = await graph.ainvoke({"messages": [HumanMessage(provider.QUESTION)], "files": skill.files()},
                                config, context=request)
    history = parent._inputs[-1]
    assert SKILL_PATH in parent._inputs[0][0].text
    assert {call["id"] for message in history if isinstance(message, AIMessage) for call in message.tool_calls} == {
        message.tool_call_id for message in history if isinstance(message, ToolMessage)
    } == {"read", "task-1"}
    view = json.loads(next(message.content for message in history
                           if isinstance(message, ToolMessage) and message.tool_call_id == "task-1"))
    full = json.loads(next(message.content for message in result["messages"]
                           if isinstance(message, ToolMessage) and message.tool_call_id == "task-1"))
    assert view["citations"][0]["id"] == full["citations"][0]["id"] == 1
    assert "answer" not in view["citations"][0]
    assert provider.MARKER in full["citations"][0]["answer"] and provider.MARKER in view["answer"]
    assert len(full["citations"][0]["answer"]) > 32_000
    assert view["termination_reason"] == full["termination_reason"] == "completed"


@pytest.mark.asyncio
async def test_recreated_parent_charges_resume_against_existing_budget(services):
    from app.harness.business_adapter import RunContext
    from app.harness.context_budget import ContextBudget
    from app.harness.factory import build_harness
    from app.harness.skills import load_skill
    from tests.enterprise.test_harness import COMPLAINT

    skill = load_skill()
    saver = InMemorySaver()
    model = CapturingParent(responses=[AIMessage(content="", tool_calls=[task()])])
    budget = ContextBudget()
    saved_config = {"configurable": {"thread_id": "synthetic-approval"}}
    context = RunContext(OWNER, 17, COMPLAINT, 1)
    graph = build_harness(model, approval=True, checkpointer=saver, skill=skill, context_budget=budget)
    paused = await graph.ainvoke({"messages": [HumanMessage(COMPLAINT)], "files": skill.files()},
                                saved_config, context=context)
    spent = paused["enterprise_parent_input_tokens"]
    assert paused["__interrupt__"] and spent > 0
    restarted = CapturingParent(responses=[AIMessage(content="Done")])
    graph = build_harness(restarted, approval=True, checkpointer=saver, skill=skill, context_budget=budget)
    resumed = await graph.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), saved_config, context=context)
    assert resumed["enterprise_parent_input_tokens"] > spent * 2
    assert (await graph.aget_state(saved_config)).values["enterprise_parent_input_tokens"] == resumed[
        "enterprise_parent_input_tokens"]
    assert len(restarted._inputs) == len(services.rows) == 1


@pytest.mark.asyncio
async def test_compaction_drops_an_entire_old_tool_batch(services):
    from app.harness.business_adapter import RunContext
    from app.harness.context_budget import ContextBudget
    from app.harness.factory import build_harness

    message = "请继续处理合成请求"
    call = {"name": "read_file", "id": "old", "args": {"file_path": "/scratch/synthetic.txt"}}
    transcript = [HumanMessage(message), AIMessage(content="", tool_calls=[call]),
                  ToolMessage("历史合成工具数据" * 3000, tool_call_id="old"), AIMessage(content="已读取")]
    parent = CapturingParent(responses=[AIMessage(content="完成")])
    graph = build_harness(parent, context_budget=ContextBudget())
    original = await graph.ainvoke({"messages": transcript}, context=RunContext(OWNER, 17, message, 1))
    assert [msg.text for msg in parent._inputs[0][1:]] == [message, "已读取"]
    assert any(isinstance(msg, ToolMessage) and msg.tool_call_id == "old" for msg in original["messages"])
