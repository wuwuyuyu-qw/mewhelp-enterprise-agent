"""A deterministic parent model for the offline Compose acceptance profile."""
import hashlib
import logging
import os
from pathlib import Path

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr


class LabParent(BaseChatModel):
    model_name: str = "synthetic-enterprise:" + hashlib.sha256(Path(__file__).read_bytes()).hexdigest()

    @property
    def _llm_type(self):
        return "synthetic-enterprise"

    def bind_tools(self, tools, **kwargs):
        assert {tool.name for tool in tools} == {"task", "write_todos", "read_file"}
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            response = AIMessage(content="INTERNAL_PARENT_TEXT")
        else:
            response = AIMessage(content="", additional_kwargs={"reasoning_content": "INTERNAL_PARENT_THOUGHT"},
                                 tool_calls=[{"name": "task", "id": "fixture-delegation", "args": {
                                     "subagent_type": "mewhelp", "description": "UNTRUSTED_TASK_DESCRIPTION",
                                 }}])
        return ChatResult(generations=[ChatGeneration(message=response)])


class SkillLabParent(LabParent):
    """Drive four model calls across the same persisted turn in the C1a lab."""

    _phases: list[str] = PrivateAttr(default_factory=list)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        from app.harness.skills import SKILL_NAME, SKILL_PATH

        replies = {item.tool_call_id: item for item in messages if isinstance(item, ToolMessage)}
        if "fixture-skill" not in replies:
            assert SKILL_NAME in str(messages[0].content)
            phase, name, call_id, args = "read_skill", "read_file", "fixture-skill", {"file_path": SKILL_PATH}
        elif "fixture-delegation" not in replies:
            assert "## 异常处理" in replies["fixture-skill"].content
            phase, name, call_id = "delegate", "task", "fixture-delegation"
            args = {"subagent_type": "mewhelp", "description": "UNTRUSTED_TASK_DESCRIPTION owner=bob customer_id=bob order_id=9999"}
        else:
            step = 1 if "fixture-todo-1" not in replies else 2 if "fixture-todo-2" not in replies else 3
            assert step <= 2, "Fifth parent model call exceeded the persisted four-call budget"
            phase, name, call_id = f"todo_{step}", "write_todos", f"fixture-todo-{step}"
            args = {"todos": [{"content": "合成验收进度", "status": "in_progress" if step == 1 else "completed"}]}
        self._phases.append(phase)
        metadata = getattr(run_manager, "metadata", None) or {}
        logging.getLogger("uvicorn.error").info("c1a_parent run=%s instance=%s phase=%s",
                                                 metadata.get("enterprise_run"), metadata.get("instance_id"), phase)
        response = AIMessage(content="", tool_calls=[{"name": name, "id": call_id, "args": args}])
        return ChatResult(generations=[ChatGeneration(message=response)])


def lab_profile():
    """Supply the same model and optional bundled skill to provisioning and launch."""
    if os.getenv("MEWHELP_ENTERPRISE_SKILLS") != "1":
        return LabParent(), None
    from app.harness.skills import load_skill

    return SkillLabParent(), load_skill()


def lab_context_budget():
    if os.getenv("MEWHELP_ENTERPRISE_CONTEXT_BUDGET") == "1":
        from app.harness.context_budget import ContextBudget

        return ContextBudget()
    return None
