"""A single durable dispatch slot for the existing Enterprise Harness."""
import asyncio
from contextlib import aclosing, nullcontext, suppress
from dataclasses import dataclass
import hashlib
import json
import logging
import re
import sqlite3

from langchain_core.messages import HumanMessage
from langsmith import tracing_context
from langgraph.types import Command
from openai import APIError
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.core.enterprise_tracing import begin_business, observe_usage, record_outcome
from app.core.execution import UsageCollector, execution_scope
from app.core.retrieval_errors import ModelUnavailable, RetrievalFailure, VectorUnavailable
from app.harness.business_adapter import RunContext
from app.harness.context_budget import ContextBudget, ContextLimitExceeded
from app.harness.factory import build_harness
from app.harness.skills import SkillSnapshot
from app.harness.store import EnterpriseStore, RunConflict, RunNotFound
from app.tools import business

logger = logging.getLogger(__name__)
POLL_SECONDS = 0.25
_PUBLIC_TOOLS = {"query_faq", "query_order", "query_logistics", "query_warranty", "query_return_status"}


def profile_digest(model, approval: bool, *, skill: SkillSnapshot | None = None,
                   context_budget: ContextBudget | None = None) -> str:
    payload = {"parent": getattr(model, "model_name", model._llm_type), "approval": approval,
               "services": [settings.chat_model, settings.embed_model, settings.rerank_model,
                            settings.retrieval_collection, settings.skip_coref_without_history,
                            settings.compound_agent_enabled, settings.evidence_selection_enabled]}
    if skill is not None:
        payload["skill"] = skill.identity()
    if context_budget is not None:
        payload["parent_context"] = context_budget.identity()
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class EnterpriseProfile:
    approval: bool
    skill: SkillSnapshot | None
    context_budget: ContextBudget | None
    digest: str

    @classmethod
    def freeze(cls, model, approval: bool, skill: SkillSnapshot | None = None,
               context_budget: ContextBudget | None = None):
        digest = profile_digest(model, approval, skill=skill, context_budget=context_budget)
        return cls(approval=approval, skill=skill, context_budget=context_budget, digest=digest)


def _pick(record, keys):
    return {key: value for key in keys if isinstance(value := record.get(key), (str, int, float, bool))}


def _public_result(result):
    # Some compatible providers put reasoning markers in their text channel.
    answer = re.sub(r"<think\b[^>]*>[\s\S]*?(?:</think\s*>|\Z)", "", result["answer"], flags=re.IGNORECASE)
    if not answer.strip():
        raise ValueError("business answer was empty")
    decision = result.get("logistics_decision")
    return {"answer": answer, "citations": [
                _pick(cite, ("n", "id", "question", "answer", "section_path", "content_type"))
                for cite in result["citations"]
            ], "logistics_decision": _pick(decision, ("decision", "issue_type", "reason", "order_id", "summary"))
            if isinstance(decision, dict) else None,
            "suggested_actions": [{"type": "transfer_human"} for action in result["suggested_actions"]
                                  if action.get("type") == "transfer_human"],
            "termination_reason": result.get("termination_reason")}


def _completion_frames(run, result):
    frames = [("citations", {"items": result["citations"]})]
    if result["logistics_decision"]:
        frames.append(("logistics_decision", result["logistics_decision"]))
    text = result["answer"]
    frames.extend(("delta", {"text": text[i:i + 256]}) for i in range(0, len(text), 256))
    if result["suggested_actions"]:
        frames.append(("actions", {"items": result["suggested_actions"]}))
    frames.append(("done", {"conversation_id": run["conversation_id"],
                            "termination_reason": result["termination_reason"]}))
    return frames


def _thread(cid, namespace=""):
    return {"configurable": {"thread_id": f"enterprise:{cid}", "checkpoint_ns": namespace}}


def _ref(record):
    return {key: record.config["configurable"][key] for key in ("thread_id", "checkpoint_ns", "checkpoint_id")}


def _saved_interrupt(record, interrupt_id):
    for _, channel, value in record.pending_writes or ():
        if channel == "__interrupt__":
            if any(getattr(item, "id", None) == interrupt_id for item in (value if isinstance(value, (list, tuple)) else (value,))):
                return True
    return False


class EnterpriseService:
    def __init__(self, model, saver, instance, *, profile: EnterpriseProfile, tracing=None):
        self.saver = saver
        self.instance = instance
        self.profile = profile
        self.tracing = tracing
        self.store = EnterpriseStore(instance.identity, profile.digest)
        self.graph = build_harness(model, checkpointer=saver, approval=profile.approval, skill=profile.skill,
                                   context_budget=profile.context_budget)
        self.wake = asyncio.Event()

    async def check_empty(self, cid):
        if await self.saver.aget_tuple(_thread(cid)) is not None:
            raise RunConflict("新会话的 checkpoint 不为空")

    def _metadata(self, run):
        return {**self.instance.identity.metadata(), "profile_digest": self.store.profile_digest,
                "enterprise_run": run["id"], "enterprise_owner": run["owner"],
                "enterprise_conversation": run["conversation_id"], "enterprise_message": run["message_id"]}

    async def _checkpoint(self, run, namespace=""):
        record = await self.saver.aget_tuple(_thread(run["conversation_id"], namespace))
        if record is None or any(record.metadata.get(key) != value for key, value in self._metadata(run).items()):
            raise RunConflict("checkpoint 属于不同的执行或实例配置")
        return record

    async def _leaf(self, run, namespace, interrupt_id):
        child = await self._checkpoint(run, namespace)
        values = child.checkpoint["channel_values"]
        if (values.get("user_id") != run["owner"] or values.get("conversation_id") != run["conversation_id"]
                or (values.get("task_context") or {}).get("task_id") != run["id"]
                or not _saved_interrupt(child, interrupt_id)):
            raise RunConflict("子图中断归属证据不匹配")
        return child

    def _check_skill_snapshot(self, values):
        if self.profile.skill is not None and not self.profile.skill.matches(values.get("files")):
            raise RunConflict("checkpoint 的技能快照与当前发布身份不匹配")

    async def check_pause(self, run, value):
        pause, proof = run["pause"] or {}, run["proof"] or {}
        root = await self._checkpoint(run)
        snapshot = await self.graph.aget_state(_thread(run["conversation_id"]))
        if (_ref(root) != proof.get("root") or not snapshot.next or len(snapshot.interrupts) != 1
                or snapshot.config["configurable"].get("checkpoint_id") != _ref(root)["checkpoint_id"]
                or snapshot.interrupts[0].id != pause.get("interrupt_id")):
            raise RunConflict("当前 checkpoint 与暂停回执不匹配")
        self._check_skill_snapshot(snapshot.values)
        if pause["kind"] == "select_order":
            leaf_ref = proof.get("leaf")
            if not leaf_ref:
                raise RunConflict("缺少子图暂停证据")
            child = await self._leaf(run, leaf_ref["checkpoint_ns"], pause["interrupt_id"])
            if _ref(child) != leaf_ref:
                raise RunConflict("子图 checkpoint 已变化")
            if value not in {order["order_id"] for order in pause["orders"]} or not business.owns_order(run["owner"], value):
                raise RunConflict("请选择当前账号自己的订单")

    async def _pause(self, run, root, snapshot, leaves):
        if len(snapshot.interrupts) != 1:
            raise RunConflict("只支持一个待处理的中断")
        item = snapshot.interrupts[0]
        payload = item.value
        pause = {"conversation_id": run["conversation_id"], "interrupt_id": item.id}
        proof = {"root": _ref(root)}
        if isinstance(payload, dict) and payload.get("type") == "select_order" and item.id in leaves:
            child = await self._leaf(run, leaves[item.id], item.id)
            proof["leaf"] = _ref(child)
            pause.update(kind="select_order", orders=[
                _pick(order, ("order_id", "product", "status")) for order in payload["orders"]
                if business.owns_order(run["owner"], order["order_id"])
            ])
            event = "interrupt"
        else:
            actions = payload.get("action_requests", ()) if isinstance(payload, dict) else ()
            if (not self.profile.approval or len(actions) != 1 or actions[0].get("name") != "task"
                    or actions[0].get("args", {}).get("subagent_type") != "mewhelp"):
                raise RunConflict("不支持此审批动作")
            pause.update(kind="tool_approval", tool="task", allowed_decisions=["approve", "reject"])
            event = "approval"
        await self._finish(run, "paused", frames=[(event, pause)], pause=pause, proof=proof)

    async def supervise(self):
        reconcile = False
        while True:
            try:
                if reconcile:
                    await self.store.recover()
                    reconcile = False
                self.wake.clear()
                run = await self.store.claim(self.instance.instance_id)
                if run is not None:
                    await self._watch(run)
                    continue
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=POLL_SECONDS)
                except TimeoutError:
                    pass
            except SQLAlchemyError as exc:
                logger.warning("enterprise persistence temporarily unavailable type=%s", type(exc).__name__)
                reconcile = True
                await asyncio.sleep(POLL_SECONDS)

    async def _watch(self, run):
        task = asyncio.create_task(self._execute(run), name=f"enterprise-{run['id']}")
        try:
            while not task.done():
                finished, _ = await asyncio.wait({task}, timeout=POLL_SECONDS)
                if not finished and await self.store.cancel_requested(run):
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                    await self._finish(run, "unknown")
                    return
            await task
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def _finish(self, run, status, **kwargs):
        await self.store.finish(run, status, **kwargs)
        record_outcome(status, (kwargs.get("error") or {}).get("code"))

    async def _execute(self, run):
        dispatch = self.tracing.dispatch(run) if self.tracing else nullcontext()
        with tracing_context(enabled=False), dispatch:
            await self._execute_turn(run)

    async def _execute_turn(self, run):
        try:
            message = await self.store.input(run)
            if run["pending"] is not None:
                await self.check_pause(run, run["pending"]["value"])
            else:
                await self.check_empty(run["conversation_id"])
        except (RunConflict, RunNotFound):
            await self._finish(run, "failed", error={"code": "BINDING_CONFLICT", "message": "执行归属证据不匹配"})
            return
        except (sqlite3.Error, OSError):
            await self._finish(run, "unknown", error={"code": "EXECUTION_UNKNOWN", "message": "无法读取 checkpoint"})
            return
        try:
            async with asyncio.timeout(settings.turn_timeout_seconds):
                await self._stream(run, message)
        except VectorUnavailable as exc:
            await self._finish(run, "failed", error={"code": "VECTOR_UNAVAILABLE", "message": exc.message})
        except RetrievalFailure as exc:
            await self._finish(run, "failed", error={"code": "RETRIEVAL_FAILED", "message": exc.message})
        except (ModelUnavailable, APIError):
            await self._finish(run, "failed", error={"code": "MODEL_UNAVAILABLE", "message": ModelUnavailable.message})
        except ContextLimitExceeded as exc:
            status = "unknown" if exc.after_delegation else "failed"
            message = "父层上下文超限，业务执行结果未确认" if exc.after_delegation else "父层上下文超限"
            await self._finish(run, status, error={"code": "CONTEXT_LIMIT_EXCEEDED", "message": message})
        except TimeoutError:
            await self._finish(run, "unknown", error={"code": "DEADLINE_EXCEEDED", "message": "执行超时，结果未确认"})
        except SQLAlchemyError:
            raise
        except Exception as exc:
            logger.warning("enterprise execution unresolved run=%s type=%s", run["id"], type(exc).__name__)
            await self._finish(run, "unknown", error={"code": "EXECUTION_UNKNOWN", "message": "无法核实执行结果"})

    async def _stream(self, run, message):
        cid = run["conversation_id"]
        context = RunContext(run["owner"], cid, message, run["message_id"])
        config = {**_thread(cid), "metadata": {**self._metadata(run), "instance_id": self.instance.instance_id}}
        adapter = None
        leaves = {}
        emitted = 0
        if run["pending"] is not None:
            argument = Command(resume={run["pause"]["interrupt_id"]: run["pending"]["value"]})
            if run["pause"]["kind"] == "select_order":
                begin_business()
        else:
            argument = {"messages": [HumanMessage(message)]}
            if self.profile.skill is not None:
                argument["files"] = self.profile.skill.files()
        with execution_scope(settings.turn_timeout_seconds, task_id=run["id"]) as scope, observe_usage(scope):
            config["callbacks"] = [UsageCollector(scope)]
            source = self.graph.astream(argument, config, context=context,
                                        stream_mode=["updates", "checkpoints"], subgraphs=True,
                                        version="v2", durability="sync")
            async with aclosing(source):
                async for part in source:
                    ns = part["ns"]
                    if (part["type"] == "updates" and len(ns) == 1 and ns[0].startswith("tools:")
                            and "project" in part["data"]):
                        adapter = ns[0]
                    if (part["type"] == "updates" and len(ns) == 2 and ns[0].startswith("tools:")
                            and ns[1].startswith("business:")):
                        for item in part["data"].get("__interrupt__", ()):
                            leaves[item.id] = "|".join(ns)
                    if len(scope.tool_events) > emitted:
                        frames = [("tool", {"name": event["tool"], "status": "succeeded" if event["ok"] else "failed"})
                                  for event in scope.tool_events[emitted:] if event["tool"] in _PUBLIC_TOOLS]
                        emitted = len(scope.tool_events)
                        if frames:
                            await self.store.tool_events(run, frames)

        root = await self._checkpoint(run)
        snapshot = await self.graph.aget_state(_thread(cid))
        self._check_skill_snapshot(snapshot.values)
        if snapshot.interrupts:
            await self._pause(run, root, snapshot, leaves)
            return
        if snapshot.next:
            raise RunConflict("执行缺少终态证据")
        if adapter is None:
            if (run["pending"] and run["pause"]["kind"] == "tool_approval"
                    and run["pending"]["value"]["decisions"][0]["type"] == "reject"):
                await self._finish(run, "cancelled", proof={"root": _ref(root)})
                return
            await self._finish(run, "failed", error={"code": "NO_BUSINESS_RESULT", "message": "本轮没有业务回执"})
            return
        child = await self._checkpoint(run, adapter)
        result = _public_result(child.checkpoint["channel_values"]["structured_response"])
        await self._finish(run, "completed", result=result, frames=_completion_frames(run, result),
                                proof={"root": _ref(root), "adapter": _ref(child)})
