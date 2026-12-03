# 来源：公众号@小林coding
# 后端八股网站：xiaolincoding.com
# Agent网站：xiaolinnote.com
# 简历模版：jianli.xiaolinnote.com
import logging

from fastapi import APIRouter, Depends, HTTPException
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from openai import APIError
from sqlalchemy.exc import SQLAlchemyError

from app.graph import runtime
from app.core.auth import Principal, require_principal, require_conversation_owner
from app.core.retrieval_errors import ModelUnavailable, RetrievalFailure
from app.graph.nodes import resolve_answer
from app.schemas.agent import AgentRequest, AgentResponse, ToolCallView, ToolResultView

logger = logging.getLogger(__name__)
router = APIRouter()


def _views_from_state(state):
    """Expose this logical turn, not another order's earlier tool history."""
    calls, results = [], []
    messages = state.get("messages", [])
    start = next((i for i in range(len(messages) - 1, -1, -1)
                  if isinstance(messages[i], HumanMessage)), -1)
    for m in messages[start + 1:]:
        if isinstance(m, AIMessage) and m.tool_calls:
            for tc in m.tool_calls:
                calls.append(ToolCallView(id=tc["id"], name=tc["name"], args=tc["args"]))
        elif isinstance(m, ToolMessage):
            results.append(ToolResultView(
                tool_call_id=m.tool_call_id, name=m.name or "", ok=(m.status != "error"),
                content=m.content))
    return calls, results


@router.post("/api/agent", response_model=AgentResponse)
async def run_agent(req: AgentRequest, principal: Principal = Depends(require_principal)) -> AgentResponse:
    if req.conversation_id is not None:
        await require_conversation_owner(req.conversation_id, principal)
    try:
        out = await runtime.run_turn(principal.user_id, req.message, req.conversation_id)
    except runtime.ConversationNotFound:
        raise HTTPException(status_code=404, detail="会话不存在")
    except runtime.session_binding.BindingConflict as exc:
        raise HTTPException(status_code=409, detail=exc.message)
    except runtime.ConversationBusy:
        raise HTTPException(status_code=409, detail="该会话正在处理，请等待当前回复结束")
    except runtime.TurnExecutionTimeout:
        raise HTTPException(status_code=504, detail="本轮查询尚未完成，已停止自动判断；请稍后重试")
    except SQLAlchemyError:
        logger.exception("数据库错误 user_id=%s", principal.user_id)
        raise HTTPException(status_code=503, detail="数据库暂时不可用,请稍后重试")
    except RetrievalFailure as exc:
        logger.warning("Knowledge retrieval failed user_id=%s", principal.user_id, exc_info=True)
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except (APIError, ModelUnavailable) as exc:
        logger.warning("Model request failed user_id=%s", principal.user_id, exc_info=True)
        raise HTTPException(status_code=502, detail=ModelUnavailable.message) from exc
    except Exception:
        logger.exception("图编排失败 user_id=%s", principal.user_id)
        raise HTTPException(status_code=500, detail="本轮处理失败，请稍后重试")

    state = out["state"]
    calls, results = _views_from_state(state)
    return AgentResponse(
        request_triage=state.get("request_triage") or None,
        compound_plan=state.get("compound_plan") or None,
        compound_completion=state.get("compound_completion") or None,
        conversation_id=out["conversation_id"],
        answer=resolve_answer(state),
        tool_calls=calls,
        tool_results=results,
        suggested_actions=runtime.dedup_actions(state.get("suggested_actions", [])),
        logistics_decision=state.get("logistics_decision"),
        task_context=state.get("task_context"),
        execution_summary=state.get("execution_summary"),
        answer_validation=state.get("answer_validation"),
        citations=state.get("citations") or [],
        policy_assessment=state.get("policy_assessment") or None,
        interrupt=out.get("interrupt"),
    )
