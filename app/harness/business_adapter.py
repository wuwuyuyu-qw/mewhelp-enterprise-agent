"""Run the existing business graph inside a Deep Agents task."""
from dataclasses import dataclass

from deepagents import CompiledSubAgent
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Overwrite
from typing_extensions import TypedDict

from app.core.execution import current_execution, detached_execution
from app.core.enterprise_tracing import begin_business, end_business
from app.graph.build import build_graph
from app.graph.nodes import resolve_answer
from app.graph.runtime import _graph_input
from app.graph.state import ConversationState


@dataclass(frozen=True)
class RunContext:
    """Identity and input supplied by the server after admission."""

    owner: str
    conversation_id: int
    original_message: str
    message_id: int

    def __post_init__(self) -> None:
        if not isinstance(self.owner, str) or not self.owner.strip():
            raise ValueError("RunContext requires an owner")
        if type(self.conversation_id) is not int or self.conversation_id < 1:
            raise ValueError("RunContext requires a positive conversation ID")
        if not isinstance(self.original_message, str) or not self.original_message.strip():
            raise ValueError("RunContext requires the original user message")
        if type(self.message_id) is not int or self.message_id < 1:
            raise ValueError("RunContext requires a positive message ID")


class BusinessResult(TypedDict):
    answer: str
    citations: list[dict]
    logistics_decision: dict | None
    suggested_actions: list[dict]
    termination_reason: str | None


class _AdapterState(ConversationState):
    structured_response: BusinessResult


class _AdapterOutput(MessagesState):
    structured_response: BusinessResult


def _prepare(_state: _AdapterState, runtime: Runtime[RunContext]) -> dict:
    context = runtime.context
    if not isinstance(context, RunContext):
        raise ValueError("MewHelp delegation requires a server-supplied RunContext")
    begin_business()
    scope = current_execution()
    # Build this turn's task context from the admitted input. The caller may
    # already have an execution scope, but its initial_context belongs to its graph.
    with detached_execution():
        fields = _graph_input(context.owner, context.original_message, context.conversation_id,
                              context.message_id, "", 0)
    if scope is not None:
        fields["task_context"].update(task_id=scope.task_id, request_id=scope.request_id)
    # The task tool supplies a model-written HumanMessage. Replace it with
    # the original user message anchored to the server's message ID.
    fields["messages"] = Overwrite(fields["messages"])
    return fields


def _project(state: _AdapterState) -> dict:
    result: BusinessResult = {
        "answer": resolve_answer(state),
        "citations": state.get("citations") or [],
        "logistics_decision": state.get("logistics_decision") or None,
        "suggested_actions": state.get("suggested_actions") or [],
        "termination_reason": (state.get("task_context") or {}).get("termination_reason"),
    }
    end_business()
    return {"structured_response": result}


def build_business_subagent() -> CompiledSubAgent:
    adapter = StateGraph(_AdapterState, context_schema=RunContext,
                         input_schema=MessagesState, output_schema=_AdapterOutput)
    adapter.add_node("prepare", _prepare)
    adapter.add_node("business", build_graph())
    adapter.add_node("project", _project)
    adapter.add_edge(START, "prepare")
    adapter.add_edge("prepare", "business")
    adapter.add_edge("business", "project")
    adapter.add_edge("project", END)
    return {"name": "mewhelp", "description": "Answer the customer's request using the read-only MewHelp business graph.",
            "mode": "isolated", "runnable": adapter.compile()}
