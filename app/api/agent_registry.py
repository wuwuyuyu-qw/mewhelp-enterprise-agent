"""Admin-only Agent registration and draft history. Deliberately no apply route."""
import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core import agent_registry
from app.core.auth import Principal, require_admin
from app.core.job_database import UnsafeJobDatabase
from app.db.agent_repository import AgentNotFound, RevisionConflict
from app.schemas.agent_registry import AgentConfig, CreateRevision, config_diff
from app.db import release_repository
from app.core.release_identity import build_identity


class PrivateValidationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def private_handler(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                # FastAPI's default errors echo rejected inputs, potentially secrets.
                raise HTTPException(422, "参数无效：仅接受规定的配置字段、数值范围与 UUID") from None
        return private_handler


router = APIRouter(prefix="/api/admin/agents", tags=["agent-registry"],
                   dependencies=[Depends(require_admin)], route_class=PrivateValidationRoute)


async def repository():
    repo = None
    try:
        async with asyncio.timeout(5):
            repo = await agent_registry.open_repository()
            yield repo
    except AgentNotFound:
        raise HTTPException(404, "Agent 未注册或版本不存在") from None
    except RevisionConflict:
        raise HTTPException(409, "版本冲突或完整性检查失败，请刷新后检查请求") from None
    except (UnsafeJobDatabase, SQLAlchemyError, TimeoutError, ValidationError):
        raise HTTPException(503, "Agent 注册存储未配置、安全检查未通过或暂不可用") from None
    finally:
        if repo is not None:
            await repo.close()


@router.get("")
async def list_agents(repo=Depends(repository)):
    return {"agents": await repo.list_agents()}


@router.post("/mewhelp/register")
async def register(principal: Principal = Depends(require_admin), repo=Depends(repository)):
    return await repo.register(principal.user_id)


@router.get("/mewhelp/runtime")
async def runtime():
    # Remains inspectable even if the registration store is unavailable.
    try:
        return agent_registry.runtime_snapshot()
    except ValidationError:
        raise HTTPException(503, "当前进程配置不符合版本 1 的可管理范围") from None


@router.post("/mewhelp/revisions", status_code=201)
async def create_revision(body: CreateRevision, principal: Principal = Depends(require_admin), repo=Depends(repository)):
    return await repo.create_revision(body, principal.user_id)


@router.get("/mewhelp/revisions")
async def history(before: int | None = Query(None, ge=1), limit: int = Query(20, ge=1, le=100), repo=Depends(repository)):
    return await repo.history(before=before, limit=limit)


@router.get("/mewhelp/revisions/{revision_id}")
async def detail(revision_id: UUID, repo=Depends(repository)):
    return await repo.get_revision(str(revision_id))


@router.get("/mewhelp/diff")
async def diff(left: UUID, right: UUID, repo=Depends(repository)):
    a = await repo.get_revision(str(left))
    b = await repo.get_revision(str(right))
    return {"left": a["id"], "right": b["id"], "changes": config_diff(AgentConfig(**a["config"]), AgentConfig(**b["config"])),
            "scope": "saved_drafts_only", "activation_supported": False}


class ReleaseIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    revision_id: UUID
    rollback_of: UUID | None = None


@router.post("/mewhelp/releases", status_code=202)
async def create_release(body: ReleaseIntent, principal: Principal = Depends(require_admin), repo=Depends(repository)):
    try:
        identity = await asyncio.to_thread(build_identity)
    except (OSError, ValueError, ImportError):
        raise HTTPException(503, "无法识别当前构建") from None
    return await release_repository.submit(repo, str(body.revision_id), str(body.request_id), principal.user_id,
                                           identity, str(body.rollback_of) if body.rollback_of else None)


@router.get("/mewhelp/releases")
async def release_history(limit: int = Query(20, ge=1, le=100), repo=Depends(repository)):
    return {"releases": await release_repository.history(repo, limit)}


@router.get("/mewhelp/releases/{release_id}")
async def release_detail(release_id: UUID, repo=Depends(repository)):
    return await release_repository.get(repo, str(release_id))
