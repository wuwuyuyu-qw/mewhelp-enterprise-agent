"""Bound model-facing parent context without rewriting the checkpoint transcript."""
from dataclasses import asdict, dataclass
import json

from langchain.agents.middleware.types import AgentMiddleware, AgentState, ExtendedModelResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.types import Command
from typing_extensions import NotRequired


@dataclass(frozen=True)
class ContextBudget:
    max_input_tokens: int = 16_000
    max_turn_input_tokens: int = 48_000

    def __post_init__(self):
        if not 0 < self.max_input_tokens <= self.max_turn_input_tokens:
            raise ValueError("Invalid parent context budget")

    def identity(self):
        return {"algorithm": "estimate-v1", **asdict(self)}


class ContextLimitExceeded(ValueError):
    def __init__(self, *, after_delegation: bool):
        super().__init__("Parent context budget exceeded")
        self.after_delegation = after_delegation


class _ContextState(AgentState):
    enterprise_parent_input_tokens: NotRequired[int]


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _estimate(value):
    # Byte-based estimate independent of provider or network. Non-ASCII bytes
    # count separately, so dense CJK or emoji do not fit by character count alone.
    wire = _json(value)
    ascii_size = sum(char.isascii() for char in wire)
    return (ascii_size + 2) // 3 + len(wire.encode("utf-8")) - ascii_size


def _message_cost(message):
    wire = {"role": message.type, "content": message.content, "name": message.name,
            "extra": message.additional_kwargs}
    if isinstance(message, AIMessage):
        wire["calls"] = message.tool_calls
    if isinstance(message, ToolMessage):
        wire["call_id"] = message.tool_call_id
    return 5 + _estimate(wire)


def _fields(record, limits):
    return {key: value[:limit] if isinstance(value, str) else value
            for key, limit in limits.items()
            if isinstance(value := record.get(key), (str, int, float, bool))}


def _business_reply(message):
    if message.status != "success" or not isinstance(message.content, str):
        return message
    try:
        result = json.loads(message.content)
    except json.JSONDecodeError:
        # HITL rejection and invalid specialist names are plain-text replies.
        return message
    if not isinstance(result, dict) or "answer" not in result:
        return message
    # Citation identity and terminal reason are retained even for large answers.
    # If the remaining facts cannot fit, the request is rejected before the model.
    decision = result.get("logistics_decision")
    projected = {
        "answer": result["answer"][:480],
        "citations": [_fields(item, {"n": 64, "id": 128, "section_path": 120, "content_type": 40})
                      for item in result["citations"]],
        "logistics_decision": _fields(decision, {"decision": 80, "issue_type": 80, "reason": 160,
                                                "order_id": 96, "summary": 160}) if decision else None,
        "suggested_actions": [_fields(item, {"type": 80}) for item in result["suggested_actions"]],
        "termination_reason": result.get("termination_reason"),
    }
    return message.model_copy(update={"content": _json(projected)})


def _groups(messages):
    """Partition closed tool batches atomically and reject mismatched replies."""
    groups = []
    calls = {}
    for message in messages:
        if isinstance(message, ToolMessage):
            name = calls.pop(message.tool_call_id, None)
            if name is None:
                raise ValueError("Unpaired parent tool reply")
            if name == "task" and message.status == "success":
                message = _business_reply(message)
            groups[-1].append(message)
            continue
        if calls:
            raise ValueError("Unanswered parent tool calls")
        groups.append([message])
        if isinstance(message, AIMessage) and message.tool_calls:
            calls = {call["id"]: call["name"] for call in message.tool_calls}
            if len(calls) != len(message.tool_calls) or None in calls:
                raise ValueError("Invalid parent tool call IDs")
    if calls:
        raise ValueError("Unanswered parent tool calls")
    return groups


class ParentContextMiddleware(AgentMiddleware):
    state_schema = _ContextState

    def __init__(self, budget):
        self.budget = budget

    def _prepare(self, request):
        spent = request.state.get("enterprise_parent_input_tokens", 0)
        limit = min(self.budget.max_input_tokens, self.budget.max_turn_input_tokens - spent)
        groups = _groups(request.messages)
        costs = [sum(_message_cost(message) for message in group) for group in groups]
        required = {0, len(groups) - 1}
        required.update(i for i, group in enumerate(groups) if isinstance(group[0], HumanMessage)
                        or (isinstance(group[0], AIMessage)
                            and any(call["name"] == "task" for call in group[0].tool_calls)))
        total = sum(costs) + 16 + _estimate([convert_to_openai_tool(tool) for tool in request.tools])
        if request.system_message is not None:
            total += _message_cost(request.system_message)
        for index, cost in enumerate(costs):
            if total <= limit:
                break
            if index not in required:
                groups[index] = []
                total -= cost
        if total > limit:
            delegated = any(isinstance(message, AIMessage) and any(call["name"] == "task" for call in message.tool_calls)
                            for message in request.state["messages"])
            raise ContextLimitExceeded(after_delegation=delegated)
        compacted = [message for group in groups for message in group]
        return request.override(messages=compacted), spent + total

    @staticmethod
    def _save(response, spent):
        if isinstance(response, ExtendedModelResponse):
            update = dict(response.command.update or {}) if response.command else {}
            response = response.model_response
        else:
            update = {}
        update["enterprise_parent_input_tokens"] = spent
        return ExtendedModelResponse(response, Command(update=update))

    def wrap_model_call(self, request, handler):
        compacted, spent = self._prepare(request)
        return self._save(handler(compacted), spent)

    async def awrap_model_call(self, request, handler):
        compacted, spent = self._prepare(request)
        return self._save(await handler(compacted), spent)
