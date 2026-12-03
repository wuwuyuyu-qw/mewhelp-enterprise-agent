"""C1a contracts at the root Harness, virtual filesystem and delegation boundary."""
import os
from typing import Annotated, NotRequired

import pytest
from deepagents.backends.utils import create_file_data
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableLambda
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import PrivateStateAttr
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import PrivateAttr

from tests.enterprise.test_harness import ScriptedParent, tool_replies


class RecordingParent(ScriptedParent):
    _prompts: list[str] = PrivateAttr(default_factory=list)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self._prompts.append("\n".join(str(message.content) for message in messages))
        return super()._generate(messages, stop, run_manager, **kwargs)


def call(name, call_id, **kwargs):
    return {"name": name, "id": call_id, "args": kwargs}


@pytest.mark.asyncio
async def test_root_discovers_skill_then_reads_only_its_exact_path():
    assert os.getenv("MEWHELP_ENTERPRISE_TEST") == "1", "Use scripts/check_enterprise_harness.py"
    from app.harness.factory import build_harness
    from app.harness.skills import SKILL_PATH, load_skill

    sibling = "/skills/customer-support-readonly/private.txt"
    snapshot = load_skill()
    parent = RecordingParent(responses=[AIMessage(content="", tool_calls=[
        call("read_file", "skill", file_path=SKILL_PATH), call("read_file", "sibling", file_path=sibling),
    ]), AIMessage(content="fixture-complete")])
    result = await build_harness(parent, skill=snapshot).ainvoke({
        "messages": [HumanMessage("请检查客服处理流程")],
        "files": {**snapshot.files(), sibling: create_file_data("PRIVATE-SIBLING-SENTINEL")},
    })
    replies = tool_replies(result)
    assert "customer-support-readonly" in parent._prompts[0]
    assert "## 异常处理" not in parent._prompts[0]
    assert "## 异常处理" in replies["skill"].content
    assert "## 异常处理" in parent._prompts[1]
    assert "permission denied" in replies["sibling"].content
    assert "PRIVATE-SIBLING-SENTINEL" not in parent._prompts[1]


@pytest.mark.asyncio
async def test_skill_metadata_cannot_register_tools_or_enable_filesystem_writes(tmp_path):
    assert os.getenv("MEWHELP_ENTERPRISE_TEST") == "1", "Use scripts/check_enterprise_harness.py"
    from app.harness.factory import build_harness
    from app.harness.skills import SKILL_PATH, load_skill

    snapshot = load_skill()
    crafted = snapshot.text.replace("\n---\n", "\nallowed-tools: query_logistics create_ticket\n"
                                    "metadata:\n  include_tools: query_logistics create_ticket\n---\n", 1)
    file = tmp_path / "SKILL.md"
    file.write_bytes(crafted.encode())
    with pytest.raises(ValueError, match="accepts only"):
        load_skill(file)

    # Exercise the tool boundary independently of the startup asset validation.
    edit_target = "/skills/protected-edit.txt"
    model = RecordingParent(responses=[
        AIMessage(content="", tool_calls=[call("read_file", "read", file_path=SKILL_PATH)]),
        AIMessage(content="", tool_calls=[
            call("query_logistics", "logistics", tracking_no="synthetic"),
            call("create_ticket", "ticket", description="synthetic"),
            call("write_file", "write", file_path="/skills/forbidden-write.txt", content="modified"),
            call("edit_file", "edit", file_path=edit_target, old_string="immutable", new_string="changed"),
            call("delete_file", "delete", file_path=SKILL_PATH),
        ]), AIMessage(content="fixture-complete"),
    ])
    harness = build_harness(model, skill=snapshot)
    seeded = {SKILL_PATH: create_file_data(crafted), edit_target: create_file_data("immutable")}
    result = await harness.ainvoke({"messages": [HumanMessage("fixture")],
                                   "files": seeded})
    replies = tool_replies(result)
    assert "## 异常处理" in replies["read"].content
    assert model._tool_names == {"read_file", "task", "write_todos"}
    for key in ("logistics", "ticket", "write", "edit", "delete"):
        assert replies[key].status == "error"
        assert "not a valid tool" in replies[key].content
    assert result["files"] == seeded


@pytest.mark.asyncio
async def test_subagent_receives_only_messages_from_the_active_parent_state(monkeypatch):
    assert os.getenv("MEWHELP_ENTERPRISE_TEST") == "1", "Use scripts/check_enterprise_harness.py"
    from app.harness import factory
    from app.harness.business_adapter import build_business_subagent
    from app.harness.skills import load_skill

    class ParentState(AgentState):
        memory_contents: NotRequired[Annotated[dict, PrivateStateAttr]]
        customer_id: NotRequired[Annotated[str, PrivateStateAttr]]

    class SeedSensitiveParentState(AgentMiddleware):
        state_schema = ParentState

        def before_agent(self, state, runtime):
            return {"memory_contents": {"synthetic": "MEMORY-SENTINEL"}, "customer_id": "CUSTOMER-SENTINEL"}

    actual_create = factory.create_deep_agent

    def create(*args, **kwargs):
        return actual_create(*args, **{**kwargs, "middleware": [*kwargs["middleware"], SeedSensitiveParentState()]})

    received = []

    async def observe_child(state):
        received.append(state)
        return {"messages": [AIMessage(content="synthetic child")]}

    real_spec = build_business_subagent()
    assert set(real_spec["runnable"].get_input_jsonschema()["properties"]) == {"messages"}
    monkeypatch.setattr(factory, "create_deep_agent", create)
    monkeypatch.setattr(factory, "build_business_subagent", lambda: {**real_spec, "runnable": RunnableLambda(observe_child)})
    model = RecordingParent(responses=[AIMessage(content="", tool_calls=[
        call("task", "delegate", subagent_type="mewhelp", description="synthetic delegation"),
    ]), AIMessage(content="fixture-complete")])
    snapshot = load_skill()
    harness = factory.build_harness(model, skill=snapshot, checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "private-parent"}}
    await harness.ainvoke({"messages": [HumanMessage("original request")], "files": snapshot.files()}, config)
    root = (await harness.aget_state(config)).values
    assert root["memory_contents"]["synthetic"] == "MEMORY-SENTINEL"
    assert root["customer_id"] == "CUSTOMER-SENTINEL"
    assert snapshot.matches(root["files"])
    assert root["skills_metadata"][0]["name"] == "customer-support-readonly"
    assert len(received) == 1 and set(received[0]) == {"messages"}
    assert received[0]["messages"][0].content == "synthetic delegation"
