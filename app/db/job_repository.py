"""Durable admission and fenced transitions; no runtime I/O inside transactions."""
from contextlib import asynccontextmanager
import time
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.job_models import JobBase, JobControl, JobRun

TERMINAL = frozenset({"ok", "failed", "stopped"})
ACTIVE = frozenset({"queued", "starting", "running", "stopping", "unknown"})


class JobConflict(RuntimeError):
    pass


class JobNotFound(LookupError):
    pass


def record(row: JobRun) -> dict:
    return {c.name: getattr(row, c.name) for c in JobRun.__table__.columns}


class JobRepository:
    def __init__(self, url: str):
        if not url:
            raise JobConflict("作业服务未配置 AGENTOPS_DATABASE_URL")
        if url.startswith("mysql"):
            from app.core.job_config import get_settings
            from app.core.job_database import validate_target, UnsafeJobDatabase
            try:
                validate_target(url, get_settings().database_target)
            except UnsafeJobDatabase as exc:
                raise JobConflict("作业数据库未通过独立目标校验") from exc
        # Celery calls asyncio.run per delivery. Do not reuse connections across loops.
        options = {"connect_args": {"connect_timeout": 3}} if url.startswith("mysql") else {}
        self.engine = create_async_engine(url, poolclass=NullPool, **options)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def initialize(self):
        """Explicit migration only. Never called from API/worker startup."""
        async with self.engine.begin() as conn:
            await conn.run_sync(JobBase.metadata.create_all)
            verb = "INSERT IGNORE" if conn.dialect.name == "mysql" else "INSERT OR IGNORE"
            await conn.execute(text(f"{verb} INTO job_control (id, controller_until) VALUES (1, 0)"))

    async def close(self):
        await self.engine.dispose()

    async def _now(self, session):
        if self.engine.dialect.name == "mysql":
            return float(await session.scalar(text("SELECT UNIX_TIMESTAMP(NOW(6))")))
        return time.time()

    @asynccontextmanager
    async def _locked(self):
        async with self.sessions() as session:
            try:
                if self.engine.dialect.name == "sqlite":
                    await session.execute(text("BEGIN IMMEDIATE"))
                control = await session.scalar(select(JobControl).where(JobControl.id == 1).with_for_update())
                if control is None:
                    raise JobConflict("作业表尚未初始化")
                yield session, control, await self._now(session)
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def _get(self, session, run_id):
        run = await session.get(JobRun, run_id)
        if run is None:
            raise JobNotFound(run_id)
        return run

    async def submit(self, name, digest, user, key):
        async with self._locked() as (s, control, now):
            old = await s.scalar(select(JobRun).where(JobRun.requested_by == user, JobRun.idempotency_key == key))
            if old:
                if old.name != name:
                    raise JobConflict("同一幂等键不能用于另一作业")
                return record(old)
            if control.active_run_id:
                raise JobConflict(f"已有活动或待核实作业: {control.active_run_id}")
            run = JobRun(run_id=uuid4().hex, name=name, spec_digest=digest, requested_by=user,
                         idempotency_key=key, status="queued", desired_action="run", version=0,
                         created_at=now, dispatch_after=0)
            s.add(run)
            control.active_run_id = run.run_id
            await s.flush()
            return record(run)

    async def get(self, run_id):
        async with self.sessions() as s:
            return record(await self._get(s, run_id))

    async def list(self, name=None, status=None, limit=20, offset=0):
        q = select(JobRun)
        if name:
            q = q.where(JobRun.name == name)
        if status:
            q = q.where(JobRun.status == status)
        async with self.sessions() as s:
            rows = await s.scalars(q.order_by(JobRun.created_at.desc(), JobRun.run_id.desc()).limit(limit).offset(offset))
            return [record(r) for r in rows]

    async def claim(self, run_id, owner, digest):
        async with self._locked() as (s, control, now):
            r = await self._get(s, run_id)
            if r.status != "queued" or control.active_run_id != run_id:
                return None
            if r.spec_digest != digest:
                self._finish(r, control, now, "failed", "spec_changed")
                return None
            r.status, r.owner, r.started_at, r.heartbeat_at = "starting", owner, now, now
            r.version += 1
            return record(r)

    async def latest_all(self):
        ranked = select(JobRun.run_id, func.row_number().over(
            partition_by=JobRun.name, order_by=(JobRun.created_at.desc(), JobRun.run_id.desc())
        ).label("position")).subquery()
        async with self.sessions() as s:
            rows = await s.scalars(select(JobRun).join(ranked, JobRun.run_id == ranked.c.run_id)
                                   .where(ranked.c.position == 1))
            return {r.name: record(r) for r in rows}

    async def pulse(self, run_id, owner, version, pid=None):
        async with self._locked() as (s, control, now):
            r = await self._get(s, run_id)
            if r.owner != owner or r.version != version or r.status not in {"starting", "running", "stopping"}:
                return None
            r.heartbeat_at = now
            if pid is not None:
                r.pid = pid
                if r.status == "starting":
                    r.status = "running"
            return record(r)

    def _finish(self, r, control, now, status, reason, rc=None):
        r.status, r.reason, r.returncode, r.finished_at = status, reason, rc, now
        r.version += 1
        if control.active_run_id == r.run_id:
            control.active_run_id = None

    async def finish(self, run_id, owner, version, status, reason, rc=None):
        if status not in TERMINAL:
            raise ValueError("invalid terminal status")
        async with self._locked() as (s, control, now):
            r = await self._get(s, run_id)
            if r.owner != owner or r.version != version or r.status not in {"starting", "running", "stopping"}:
                return False
            # A stop is an intent, not proof of cancellation: the executor reports the observed result.
            self._finish(r, control, now, status, reason, rc)
            return True

    async def stop(self, run_id, user):
        async with self._locked() as (s, control, now):
            r = await self._get(s, run_id)
            if r.status in TERMINAL or r.status == "unknown":
                return record(r)
            r.desired_action, r.cancelled_by = "stop", r.cancelled_by or user
            if r.status == "queued":
                self._finish(r, control, now, "stopped", "cancelled_before_start")
            else:
                r.status = "stopping"
            return record(r)

    async def uncertain(self, run_id, owner, version, reason):
        """No cleanup proof: fence executor and retain the slot for manual review."""
        async with self._locked() as (s, control, now):
            r = await self._get(s, run_id)
            if r.owner != owner or r.version != version or r.status not in {"starting", "running", "stopping"}:
                return False
            r.status, r.reason = "unknown", reason
            r.version += 1
            return True

    async def resolve(self, run_id, user, note):
        async with self._locked() as (s, control, now):
            r = await self._get(s, run_id)
            if r.status != "unknown":
                raise JobConflict("仅可处理 unknown 作业")
            r.resolved_by, r.resolution_note = user, note
            self._finish(r, control, now, "failed", "manually_verified")
            return record(r)

    async def reconcile(self, owner, *, lease=15, stale=30, dispatch=30):
        """Returns a delivery intent; caller publishes AFTER commit. Duplicate delivery is safe."""
        async with self._locked() as (s, control, now):
            if control.controller_owner != owner and control.controller_until > now:
                return None
            control.controller_owner, control.controller_until = owner, now + lease
            control.controller_seen = now
            if not control.active_run_id:
                return None
            r = await self._get(s, control.active_run_id)
            if r.status in {"starting", "running", "stopping"} and (r.heartbeat_at or 0) < now - stale:
                r.status, r.reason = "unknown", "worker_heartbeat_lost"
                r.version += 1  # fences a returning executor; slot remains held
            if r.status == "queued" and r.dispatch_after <= now:
                r.dispatch_after = now + dispatch
                return r.run_id
            return None

    async def health(self):
        async with self.sessions() as s:
            control = await s.get(JobControl, 1)
            if control is None:
                raise JobConflict("作业表尚未初始化")
            now = await self._now(s)
            return {"controller_ready": control.controller_until > now,
                    "controller_seen": control.controller_seen, "active_run_id": control.active_run_id}
