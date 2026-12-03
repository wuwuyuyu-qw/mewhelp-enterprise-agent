"""Single-router rehearsal application factory. Never imported by app.main."""
from contextlib import asynccontextmanager
import os
from pathlib import Path
from uuid import UUID
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api.auth import router as auth_router
from app.core.auth import require_admin, require_principal
from app.db.agent_repository import AgentNotFound, RevisionConflict
from app.rehearsal import database, store
from app.rehearsal.router import Lab


class RequestKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


class Resume(RequestKey):
    interrupt_id: str = Field(min_length=1,max_length=64,pattern="^[0-9a-f-]+$")


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    release_id: UUID


class Switch(Target):
    expected_generation: int = Field(ge=0,strict=True)


def create_app():
    @asynccontextmanager
    async def lifespan(app):
        root = Path(os.environ["REHEARSAL_STATE_ROOT"])
        if (Path(".env").exists() or not root.is_absolute() or root.is_symlink() or not root.is_dir()
                or Path(os.environ.get("AUTH_DB_PATH","")) != root/"lab-auth.sqlite"
                or not (root/"lab-auth.sqlite").is_file() or (root/"lab-auth.sqlite").is_symlink()
                or not (root/".rehearsal-target").is_file()
                or (root/".rehearsal-target").read_text().strip()!=os.environ["REHEARSAL_DATABASE_TARGET"]):
            raise RuntimeError("isolated rehearsal root and auth required")
        from app.config import settings
        if Path(settings.auth_db_path)!=root/"lab-auth.sqlite":
            raise RuntimeError("loaded authentication path mismatch")
        repo = await database.connect()
        try:
            lab = Lab(repo,root)
            app.state.lab = lab
            try:
                await store.abandon_running(repo)
                async with repo.sessions() as session:
                    targets = set(await session.scalars(select(store.pins.c.release_id).distinct()))
                    targets.add((await store.current(session))["release_id"])
                for release in sorted(targets-{""}):
                    try:
                        await lab.start(release)
                    except (RevisionConflict, AgentNotFound, store.Unavailable, OSError, ValueError, TimeoutError):
                        continue
                yield
            finally:
                await lab.close()
        finally:
            await repo.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(auth_router,prefix="/rehearsal")
    for cls, code in [(AgentNotFound,404),(RevisionConflict,409),(store.Unavailable,503),(SQLAlchemyError,503),(TimeoutError,503)]:
        async def error(request, exc, status=code):
            return JSONResponse({"detail":{404:"not found",409:"conflict",503:"unavailable"}[status]},status_code=status)
        app.add_exception_handler(cls,error)

    def lab(request: Request):
        return request.app.state.lab

    @app.post("/rehearsal/admin/instances")
    async def start(body: Target, admin=Depends(require_admin), router=Depends(lab)):
        return await router.start(str(body.release_id))

    @app.get("/rehearsal/admin/state")
    async def state(admin=Depends(require_admin),router=Depends(lab)):
        return await router.state()

    @app.put("/rehearsal/admin/route")
    async def switch(body: Switch,admin=Depends(require_admin),router=Depends(lab)):
        return await router.switch(str(body.release_id),body.expected_generation,admin.user_id)

    @app.post("/rehearsal/admin/instances/{instance_id}/drain")
    async def drain(instance_id: UUID,admin=Depends(require_admin),router=Depends(lab)):
        return await router.drain(str(instance_id))

    @app.post("/rehearsal/conversations")
    async def bind(body: RequestKey,user=Depends(require_principal),router=Depends(lab)):
        return await store.bind(router.repo,user.user_id,str(body.request_id),router.ready)

    @app.get("/rehearsal/conversations/{cid}")
    async def detail(cid: UUID,user=Depends(require_principal),router=Depends(lab)):
        async with router.repo.sessions() as session:
            return await store.owned(session,str(cid),user.user_id)

    @app.post("/rehearsal/conversations/{cid}/turn")
    async def turn(cid: UUID,body: RequestKey,user=Depends(require_principal),router=Depends(lab)):
        return await router.operate(str(cid),user.user_id,str(body.request_id),"turn")

    @app.post("/rehearsal/conversations/{cid}/resume")
    async def resume(cid: UUID,body: Resume,user=Depends(require_principal),router=Depends(lab)):
        return await router.operate(str(cid),user.user_id,str(body.request_id),"resume",body.interrupt_id)

    return app
