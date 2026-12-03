"""Build the single-turn Enterprise Harness with a server-owned tool list."""
from deepagents import FilesystemMiddleware, FilesystemPermission, SubAgentMiddleware, create_deep_agent
from deepagents.backends import StateBackend
from deepagents.middleware.skills import SkillsMiddleware
from langchain.agents.middleware import (
    HumanInTheLoopMiddleware, ModelCallLimitMiddleware, SummarizationMiddleware, TodoListMiddleware,
    ToolCallLimitMiddleware,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.runnables import Runnable
from langgraph.checkpoint.base import BaseCheckpointSaver

from app.harness.business_adapter import RunContext, build_business_subagent
from app.harness.context_budget import ContextBudget, ParentContextMiddleware
from app.harness.skills import SKILL_PATH, SKILL_SOURCE, SkillSnapshot


def build_harness(model: BaseChatModel, *, checkpointer: BaseCheckpointSaver | None = None,
                  approval: bool = False, skill: SkillSnapshot | None = None,
                  context_budget: ContextBudget | None = None) -> Runnable:
    """Build an async Harness for one admitted turn with an explicit chat model."""
    if not isinstance(model, BaseChatModel):
        raise TypeError("build_harness requires an injected BaseChatModel")

    backend = StateBackend()
    specialists = [build_business_subagent()]
    permissions = [FilesystemPermission(operations=["read"], paths=["/scratch/**"])]
    skill_middleware = []
    if skill is not None:
        permissions.append(FilesystemPermission(operations=["read"], paths=[SKILL_PATH]))
        skill_middleware.append(SkillsMiddleware(backend=backend, sources=[SKILL_SOURCE], tools=None))
    permissions.append(FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="deny"))
    # LangChain runs after_model hooks in reverse middleware order. Quota checks
    # must reject a second delegation before it can generate another approval.
    review = [HumanInTheLoopMiddleware(interrupt_on={
        "task": {"allowed_decisions": ["approve", "reject"]},
    })] if approval else []
    context_middleware = [ParentContextMiddleware(context_budget)] if context_budget is not None else []
    return create_deep_agent(
        model=model,
        tools=[],
        subagents=specialists,
        context_schema=RunContext,
        checkpointer=checkpointer,
        backend=backend,
        name="mewhelp-enterprise",
        system_prompt=(
            "Plan multi-step requests with write_todos. Delegate the customer's request once "
            "to the mewhelp specialist. Use its business answer and citations."
        ),
        permissions=permissions,
        middleware=[
            FilesystemMiddleware(backend=backend, tools=["read_file"], tool_token_limit_before_evict=None,
                                 human_message_token_limit_before_evict=None),
            # Deep Agents replaces its default task middleware by name.
            SubAgentMiddleware(backend=backend, subagents=specialists,
                               private_state_keys=frozenset({"files", "enterprise_parent_input_tokens"})),
            # A single turn needs no summarization call outside the model loop.
            SummarizationMiddleware(model=model, trigger=None),
            TodoListMiddleware(),
            *review,
            ToolCallLimitMiddleware(tool_name="task", run_limit=1,
                                    thread_limit=1 if checkpointer is not None else None, exit_behavior="end"),
            ModelCallLimitMiddleware(run_limit=4, thread_limit=4 if checkpointer is not None else None,
                                     exit_behavior="end"),
            *skill_middleware,
            *context_middleware,
        ],
    ).with_config({"recursion_limit": 40})
