"""Control data for the standalone rehearsal only. No business metadata or DDL at startup."""
from contextlib import asynccontextmanager
from uuid import uuid4

from sqlalchemy import (Column, Integer, JSON, MetaData, String, Table, UniqueConstraint,
                        insert, select, text, update)
from app.db.agent_repository import AgentNotFound, RevisionConflict

metadata = MetaData()
mutex = Table("lab_mutex", metadata, Column("slot",Integer,primary_key=True,autoincrement=False))
def field(name, length=36):
    return Column(name, String(length), nullable=False)

policy = Table("lab_route", metadata, Column("generation", Integer, primary_key=True, autoincrement=False),
               field("release_id"), field("actor", 64), Column("created_at", Integer, nullable=False))
pins = Table("lab_pins", metadata, Column("id", String(36), primary_key=True), field("owner", 64),
             field("request_id"), Column("generation", Integer, nullable=False), field("release_id"),
             field("revision_id"), field("digest", 64), field("build", 64), field("format"), field("volume"),
             UniqueConstraint("owner", "request_id"))
ops = Table("lab_operations", metadata, Column("seq", Integer, primary_key=True, autoincrement=True),
            field("conversation_id"), field("request_id"), field("attempt"), field("kind"),
            Column("interrupt_id", String(64)), field("status"), Column("receipt", JSON(none_as_null=True)),
            UniqueConstraint("conversation_id", "request_id"))


class Unavailable(Exception):
    pass


async def migrate(repo):
    async with repo.engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
        if not await conn.scalar(select(mutex.c.slot).where(mutex.c.slot==1)):
            await conn.execute(insert(mutex).values(slot=1))
        if not await conn.scalar(select(policy.c.actor).where(policy.c.generation == 0)):
            await conn.execute(insert(policy).values(generation=0, release_id="", actor="bootstrap", created_at=0))


@asynccontextmanager
async def locked(repo):
    async with repo.sessions.begin() as session:
        if repo.sqlite:
            await session.execute(text("BEGIN IMMEDIATE"))
        if not await session.scalar(select(mutex.c.slot).where(mutex.c.slot==1).with_for_update()):
            raise Unavailable()
        yield session


async def current(session):
    return dict((await session.execute(select(policy).order_by(policy.c.generation.desc()).limit(1))).mappings().one())


async def abandon_running(repo):
    async with locked(repo) as session:
        await session.execute(update(ops).where(ops.c.status=="running").values(status="unknown"))


async def switch(repo, release, expected, actor, ready):
    async with locked(repo) as session:
        old = await current(session)
        if old["generation"] != expected:
            raise RevisionConflict()
        ready(release)
        now = await session.scalar(text("SELECT unixepoch()" if repo.sqlite else "SELECT UNIX_TIMESTAMP()"))
        row = dict(generation=expected+1, release_id=release, actor=actor, created_at=now)
        await session.execute(insert(policy).values(**row))
        return row


async def bind(repo, owner, request, ready):
    async with locked(repo) as session:
        existing = (await session.execute(select(pins).where(pins.c.owner==owner, pins.c.request_id==request))).mappings().first()
        if existing:
            return dict(existing)
        route = await current(session)
        identity = ready(route["release_id"])
        row = dict(id=str(uuid4()), owner=owner, request_id=request, generation=route["generation"],
                   release_id=route["release_id"], **identity)
        await session.execute(insert(pins).values(**row))
        return row


async def owned(session, cid, owner):
    row = (await session.execute(select(pins).where(pins.c.id==cid, pins.c.owner==owner))).mappings().first()
    if not row:
        raise AgentNotFound()
    return dict(row)


async def begin(repo, cid, owner, request, kind, interrupt, ready):
    async with locked(repo) as session:
        pin = await owned(session, cid, owner)
        prior = (await session.execute(select(ops).where(ops.c.conversation_id==cid, ops.c.request_id==request))).mappings().first()
        if prior:
            if (kind, interrupt) != (prior["kind"], prior["interrupt_id"]):
                raise RevisionConflict()
            return pin, dict(prior), False
        latest = (await session.execute(select(ops).where(ops.c.conversation_id==cid).order_by(ops.c.seq.desc()).limit(1))).mappings().first()
        if latest and latest["status"] != "done":
            raise RevisionConflict()
        previous = latest["receipt"] if latest else {}
        if (previous.get("interrupt_id") != interrupt or (kind=="resume") != bool(interrupt)):
            raise RevisionConflict()
        ready(pin)
        row = dict(conversation_id=cid, request_id=request, kind=kind, attempt=str(uuid4()), interrupt_id=interrupt, status="running")
        await session.execute(insert(ops).values(**row))
        return pin, row | {"previous": previous.get("checkpoint")}, True


async def finish(repo, op, receipt):
    status = "done" if receipt else "unknown"
    async with locked(repo) as session:
        result = await session.execute(update(ops).where(ops.c.attempt==op["attempt"], ops.c.conversation_id==op["conversation_id"],
                ops.c.status.in_(["running","unknown"])).values(status=status, receipt=receipt))
        if result.rowcount != 1:
            raise RevisionConflict()
    return {"request_id": op["request_id"], "status": status, "receipt": receipt}
