from contextlib import asynccontextmanager
from uuid import uuid4

from sqlalchemy import select, text

from app.db.agent_models import AgentDefinition, AgentRelease, AgentRevision
from app.db.agent_repository import AgentNotFound, RevisionConflict
from app.core.release_identity import verified


def public(row):
    fields = ("id", "revision_id", "rollback_of", "actor", "digest", "build", "status", "created_at",
              "started_at", "finished_at", "deadline", "reason", "evidence")
    return {**{key: getattr(row, key) for key in fields}, "target": "isolated_rehearsal", "serving_applied": False}


@asynccontextmanager
async def locked(repo):
    async with repo.sessions.begin() as session:
        if repo.sqlite:
            await session.execute(text("BEGIN IMMEDIATE"))
        agent = await session.scalar(select(AgentDefinition).where(AgentDefinition.id == "mewhelp").with_for_update())
        if agent is None:
            raise AgentNotFound()
        clock = "unixepoch()" if repo.sqlite else "UNIX_TIMESTAMP()"
        yield session, int(await session.scalar(text("SELECT " + clock)))


async def submit(repo, revision_id, request_id, actor, build, rollback_of=None):
    async with locked(repo) as (session, now):
        existing = await session.scalar(select(AgentRelease).where(AgentRelease.actor == actor, AgentRelease.request_id == request_id))
        if existing:
            if (existing.revision_id, existing.rollback_of) != (revision_id, rollback_of):
                raise RevisionConflict()
            return public(existing)
        row = await session.get(AgentRevision, revision_id)
        if not row:
            raise AgentNotFound()
        revision = repo.revision(row)
        if revision["config"]["turn_timeout_seconds"] <= 0:
            raise RevisionConflict("incompatible timeout")
        if rollback_of:
            target = await session.get(AgentRelease, rollback_of)
            if not target or target.status != "verified" or target.revision_id != revision_id:
                raise RevisionConflict("rollback requires a previously verified target")
        if await session.scalar(select(AgentRelease.id).where(AgentRelease.active_slot == 1)):
            raise RevisionConflict("another release is active")
        release = AgentRelease(id=str(uuid4()), revision_id=revision_id, request_id=request_id, rollback_of=rollback_of,
                               actor=actor, digest=revision["digest"], build=build, status="intent", active_slot=1,
                               created_at=now, deadline=now+600)
        session.add(release)
        await session.flush()
        return public(release)


def terminate(row, now, status, reason, evidence=None):
    row.status, row.reason, row.finished_at = status, reason, now
    row.evidence, row.active_slot = evidence, None


async def claim(repo):
    async with locked(repo) as (session, now):
        row = await session.scalar(select(AgentRelease).where(AgentRelease.active_slot == 1))
        if not row:
            return None
        if row.deadline <= now:
            if row.status == "validating":
                terminate(row, now, "unknown", "validation_lease_expired")
            else:
                terminate(row, now, "failed", "intent_expired_before_start")
            return None
        if row.status != "intent":
            return None
        row.status, row.started_at, row.deadline, row.attempt = "validating", now, now+120, str(uuid4())
        return public(row) | {"attempt": row.attempt}


async def finish(repo, work, status, reason, evidence=None):
    async with locked(repo) as (session, now):
        row = await session.get(AgentRelease, work["id"])
        if row is None or row.status != "validating" or row.attempt != work["attempt"]:
            return False
        if row.deadline <= now:
            terminate(row, now, "unknown", "validation_lease_expired")
            return False
        if status not in {"verified", "failed", "unknown"}:
            raise ValueError("invalid terminal state")
        if status == "verified" and not verified(public(row) | {"attempt": row.attempt}, evidence):
            status, reason = "unknown", "unverified_receipt"
        terminate(row, now, status, reason, evidence if status == "verified" else None)
        return status


async def get(repo, release_id):
    async with repo.sessions() as session:
        row = await session.get(AgentRelease, release_id)
        if not row:
            raise AgentNotFound()
        return public(row)


async def history(repo, limit):
    async with repo.sessions() as session:
        rows = await session.scalars(select(AgentRelease).order_by(AgentRelease.created_at.desc(), AgentRelease.id.desc()).limit(limit))
        return [public(row) for row in rows]
