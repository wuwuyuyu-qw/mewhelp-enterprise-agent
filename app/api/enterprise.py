"""Standalone Enterprise HTTP app. The legacy app mounts its own chat routes."""
import asyncio
from contextlib import asynccontextmanager, suppress
import json
from pathlib import Path
from time import monotonic
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from opentelemetry.trace import StatusCode
from sqlalchemy.exc import SQLAlchemyError

from app.api.auth import router as auth_router
from app.config import settings
from app.core.auth import Principal, require_admin, require_principal
from app.core.enterprise_tracing import EnterpriseTracing, TraceSettings
from app.graph import session_binding
from app.harness.context_budget import ContextBudget
from app.harness.service import EnterpriseProfile, EnterpriseService, POLL_SECONDS
from app.harness.skills import SkillSnapshot
from app.harness.store import TERMINAL, RunConflict, RunNotFound
from app.schemas.enterprise import EnterpriseChat, EnterpriseCommand, EnterpriseResume, ToolApproval

PREFIX = "/api/enterprise"
Auth = Annotated[Principal, Depends(require_principal)]
Admin = Annotated[Principal, Depends(require_admin)]
WEB_DIR = Path(__file__).resolve().parent.parent / "harness" / "web"


def _cursor(run_id: str, header: str | None) -> int:
    if header is None:
        return 0
    key, _, suffix = header.partition(":")
    if key != run_id or not suffix.isascii() or not suffix.isdecimal() or len(suffix) > 10:
        raise HTTPException(422, "无效的事件游标")
    return int(suffix)


async def _sse(service, run_id, owner, after):
    # All preflight errors are still ordinary HTTP responses.
    initial, _ = await service.store.read(run_id, owner)
    if after > initial["last_seq"]:
        raise HTTPException(422, "事件游标超出本次执行")

    async def subscribe():
        cursor = after
        heartbeat = monotonic()
        while True:
            try:
                row, batch = await service.store.read(run_id, owner, after=cursor)
            except (SQLAlchemyError, RunNotFound):
                # The stream can be reattached after the last delivered cursor.
                return
            for event in batch:
                cursor = event["seq"]
                body = {"v": 1, "run_id": run_id, "seq": cursor, "payload": event["payload"]}
                yield f"id: {run_id}:{cursor}\nevent: {event['kind']}\ndata: {json.dumps(body, ensure_ascii=False)}\n\n"
            if cursor == row["last_seq"] and (row["status"] in TERMINAL or row["status"] == "paused"):
                yield "data: [DONE]\n\n"
                return
            if batch:
                heartbeat = monotonic()
            elif monotonic() - heartbeat >= 15:
                yield ": heartbeat\n\n"
                heartbeat = monotonic()
            await asyncio.sleep(POLL_SECONDS)

    return StreamingResponse(subscribe(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Run-Id": run_id,
        "Location": f"{PREFIX}/runs/{run_id}",
    })


def create_app(model, *, identity: session_binding.Identity, approval: bool = False,
               skill: SkillSnapshot | None = None, context_budget: ContextBudget | None = None,
               trace_settings: TraceSettings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application):
        from app.core import embeddings, policy_runtime, rerank
        from app.kb import milvus_client

        path = Path(settings.checkpointer_db_path)
        profile = EnterpriseProfile.freeze(model, approval, skill, context_budget)
        with session_binding.serve(path, identity, checkpoint_format="enterprise-v1",
                                   profile_digest=profile.digest) as instance:
            async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
                policy_runtime.current_catalog()
                await saver.setup()
                tracing = EnterpriseTracing(trace_settings) if trace_settings else None
                service = EnterpriseService(model, saver, instance, profile=profile, tracing=tracing)
                application.state.enterprise_tracing = tracing
                await service.store.recover()
                application.state.enterprise = service
                worker = asyncio.create_task(service.supervise(), name="enterprise-dispatch")
                application.state.enterprise_worker = worker
                try:
                    yield
                finally:
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
                    try:
                        await asyncio.gather(embeddings.close_client(), rerank.close_client(), milvus_client.close_client())
                    finally:
                        if tracing:
                            await asyncio.to_thread(tracing.provider.shutdown)

    application = FastAPI(title="MewHelp Enterprise Agent", lifespan=lifespan)
    application.include_router(auth_router)
    application.mount("/enterprise-assets", StaticFiles(directory=WEB_DIR / "assets"))

    @application.get("/enterprise", include_in_schema=False)
    async def web_page():
        return FileResponse(WEB_DIR / "enterprise.html", headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                                       "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            "Referrer-Policy": "no-referrer",
        })

    @application.get(f"{PREFIX}/ui/capabilities")
    async def capabilities(request: Request, _principal: Auth):
        profile = request.app.state.enterprise.profile
        return JSONResponse({"skill_configured": profile.skill is not None, "approval_enabled": profile.approval},
                            headers={"Cache-Control": "no-store"})

    if trace_settings is not None:
        @application.middleware("http")
        async def observe_http(request, call_next):
            with request.app.state.enterprise_tracing.http(request.method) as span:
                response = await call_next(request)
                route = request.scope.get("route")
                span.set_attribute("http.route", getattr(route, "path", "<unmatched>"))
                span.set_attribute("http.response.status_code", response.status_code)
                if response.status_code >= 500:
                    span.set_status(StatusCode.ERROR)
                return response

    @application.exception_handler(RunNotFound)
    async def not_found(_request, _error):
        return JSONResponse({"detail": "执行不存在或不可访问"}, status_code=404)

    @application.exception_handler(RunConflict)
    async def conflict(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @application.exception_handler(SQLAlchemyError)
    async def persistence_unavailable(_request, _error):
        return JSONResponse({"detail": "执行记录暂时不可用"}, status_code=503)

    @application.get("/healthz", include_in_schema=False)
    async def health():
        return {"status": "alive"}

    @application.get("/readyz", include_in_schema=False)
    async def ready(request: Request):
        if request.app.state.enterprise_worker.done():
            raise HTTPException(503, "执行服务未就绪")
        await request.app.state.enterprise.store.ready()
        return {"ready": True}

    @application.post(f"{PREFIX}/chat")
    async def chat(body: EnterpriseChat, request: Request, principal: Auth):
        service = request.app.state.enterprise
        receipt = await service.store.start(principal.user_id, str(body.request_id), body.message,
                                            body.conversation_id, service.check_empty)
        if service.tracing:
            service.tracing.bind_http(receipt.run_id)
        service.wake.set()
        return await _sse(service, receipt.run_id, principal.user_id, receipt.start_seq)

    @application.post(f"{PREFIX}/runs/{{run_id}}/cancel")
    async def cancel(run_id: UUID, body: EnterpriseCommand, request: Request, principal: Auth):
        service = request.app.state.enterprise
        status = await service.store.cancel(principal.user_id, str(body.request_id), str(run_id))
        service.wake.set()
        return JSONResponse({"run_id": str(run_id), "status": status}, status_code=202,
                            headers={"Cache-Control": "no-store"})

    @application.get(f"{PREFIX}/runs/{{run_id}}")
    async def status(run_id: UUID, request: Request, principal: Auth):
        row, _ = await request.app.state.enterprise.store.read(str(run_id), principal.user_id)
        return JSONResponse({"run_id": row["id"], "conversation_id": row["conversation_id"],
                             "revision_id": row["revision_id"], "status": row["status"],
                             "last_event_id": f"{row['id']}:{row['last_seq']}",
                             **{key: row[key] for key in ("pause", "result", "error") if row[key] is not None}},
                            headers={"Cache-Control": "no-store"})

    @application.get(f"{PREFIX}/runs/{{run_id}}/events")
    async def events(run_id: UUID, request: Request, principal: Auth,
                     last_event_id: Annotated[str | None, Header()] = None):
        key = str(run_id)
        return await _sse(request.app.state.enterprise, key, principal.user_id, _cursor(key, last_event_id))

    @application.get(f"{PREFIX}/approvals/{{run_id}}")
    async def approval_summary(run_id: UUID, request: Request, _principal: Admin,
                               interrupt: Annotated[str, Header(alias="X-Enterprise-Interrupt", max_length=128)]):
        summary = await request.app.state.enterprise.store.approval_summary(str(run_id), interrupt)
        return JSONResponse(summary, headers={"Cache-Control": "no-store"})

    @application.post(f"{PREFIX}/resume")
    async def resume(body: EnterpriseResume, request: Request, principal: Auth):
        review = isinstance(body, ToolApproval)
        if review and principal.role != "admin":
            raise HTTPException(403, "此操作需要管理员权限")
        service = request.app.state.enterprise
        value = {"decisions": [item.model_dump() for item in body.decisions]} if review else body.order_id
        receipt = await service.store.resume(principal.user_id, str(body.request_id), str(body.run_id),
                                             body.conversation_id, body.interrupt_id, body.kind, value, service.check_pause)
        if service.tracing:
            service.tracing.bind_http(receipt.run_id)
        service.wake.set()
        if review:
            return JSONResponse({"run_id": receipt.run_id, "request_id": str(body.request_id), "accepted": True},
                                status_code=202, headers={"Cache-Control": "no-store"})
        return await _sse(service, receipt.run_id, principal.user_id, receipt.start_seq)

    return application
