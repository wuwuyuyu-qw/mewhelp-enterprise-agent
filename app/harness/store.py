"""Enterprise admission, execution receipts, and the append-only SSE journal."""
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
from uuid import uuid4

from sqlalchemy import (BigInteger, Column, DateTime, ForeignKey, Index, Integer, JSON, MetaData,
                        String, Table, func, insert, select, text, update)
from sqlalchemy.dialects.mysql import BIGINT, VARCHAR
from sqlalchemy.exc import IntegrityError

from app.db import base, repository
from app.db.models import Conversation, Message
from app.graph.session_binding import Identity

metadata = MetaData()
_id = BigInteger().with_variant(BIGINT(unsigned=True), "mysql")
_actor = String(64).with_variant(VARCHAR(64, collation="utf8mb4_bin"), "mysql")
_mysql = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

runs = Table(
    "enterprise_runs", metadata,
    Column("id", String(36), primary_key=True),
    Column("conversation_id", _id, ForeignKey(Conversation.__table__.c.id), nullable=False, unique=True),
    Column("message_id", _id, ForeignKey(Message.__table__.c.id), nullable=False),
    Column("owner", _actor, nullable=False),
    Column("revision_id", String(36), nullable=False),
    Column("volume_id", String(36), nullable=False),
    Column("profile_digest", String(64), nullable=False),
    Column("status", String(12), nullable=False),
    Column("attempt", String(36)),
    Column("instance_id", String(36)),
    Column("last_seq", Integer, nullable=False),
    Column("pause", JSON(none_as_null=True)),
    Column("proof", JSON(none_as_null=True)),
    Column("pending", JSON(none_as_null=True)),
    Column("result", JSON(none_as_null=True)),
    Column("error", JSON(none_as_null=True)),
    Column("created_at", DateTime, server_default=func.now(), nullable=False),
    Column("updated_at", DateTime, server_default=func.now(), nullable=False),
    Index("ix_enterprise_dispatch", "volume_id", "status", "created_at"), **_mysql,
)
commands = Table(
    "enterprise_commands", metadata,
    Column("actor_id", _actor, primary_key=True),
    Column("request_id", String(36), primary_key=True),
    Column("kind", String(16), nullable=False),
    Column("digest", String(64), nullable=False),
    Column("run_id", String(36), ForeignKey(runs.c.id)),
    Column("start_seq", Integer),
    Column("interrupt_id", String(128)),
    Column("decision", String(8)),
    Column("created_at", DateTime, server_default=func.now(), nullable=False), **_mysql,
)
events = Table(
    "enterprise_events", metadata,
    Column("run_id", String(36), ForeignKey(runs.c.id), primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column("kind", String(24), nullable=False),
    Column("payload", JSON, nullable=False), **_mysql,
)

TERMINAL = frozenset({"completed", "failed", "cancelled", "unknown"})


class RunNotFound(Exception):
    pass


class RunConflict(Exception):
    pass


@dataclass(frozen=True)
class Receipt:
    run_id: str
    start_seq: int = 0


async def migrate(connection):
    """Provision once on an explicitly selected isolated connection."""
    await connection.run_sync(metadata.create_all, checkfirst=False)


@asynccontextmanager
async def _write():
    async with base.async_session() as session, session.begin():
        if session.bind.dialect.name == "sqlite":
            # SQLite is used by the offline HTTP contracts. MySQL uses row locks.
            await session.execute(text("BEGIN IMMEDIATE"))
        yield session


async def _reserve(session, actor, request_id, kind, payload):
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    key = (commands.c.actor_id == actor, commands.c.request_id == request_id)
    try:
        async with session.begin_nested():
            await session.execute(insert(commands).values(actor_id=actor, request_id=request_id,
                                                          kind=kind, digest=digest))
    except IntegrityError:
        prior = (await session.execute(select(commands).where(*key).with_for_update())).mappings().first()
        if prior is None:
            raise
        if prior["actor_id"] != actor or prior["kind"] != kind or prior["digest"] != digest:
            raise RunConflict("幂等键已用于不同请求") from None
        return Receipt(prior["run_id"], prior["start_seq"])
    return None


async def _record(session, actor, request_id, receipt, **details):
    await session.execute(update(commands).where(commands.c.actor_id == actor, commands.c.request_id == request_id)
                          .values(run_id=receipt.run_id, start_seq=receipt.start_seq, **details))


async def _row(session, run_id, *, lock=False):
    query = select(runs).where(runs.c.id == run_id)
    if lock:
        query = query.with_for_update()
    row = (await session.execute(query)).mappings().first()
    if row is None:
        raise RunNotFound()
    return row


async def _check_owner(session, cid, owner):
    current = await session.scalar(select(Conversation.user_id).where(Conversation.id == cid))
    if current != owner or current is None:
        raise RunNotFound()


async def _append(session, run, frames, **changes):
    last_seq = run["last_seq"]
    if frames:
        await session.execute(insert(events), [
            {"run_id": run["id"], "seq": seq, "kind": kind, "payload": payload}
            for seq, (kind, payload) in enumerate(frames, last_seq + 1)
        ])
    await session.execute(update(runs).where(runs.c.id == run["id"])
                          .values(last_seq=last_seq + len(frames), updated_at=func.now(), **changes))


def status_frame(status):
    return ("status", {"status": status})


class EnterpriseStore:
    def __init__(self, identity: Identity, profile_digest: str):
        self.identity = identity
        self.profile_digest = profile_digest

    def _local(self):
        return (runs.c.volume_id == self.identity.volume_id, runs.c.profile_digest == self.profile_digest)

    async def check_binding(self, session, row):
        await _check_owner(session, row["conversation_id"], row["owner"])
        binding = await repository.conversation_binding(row["conversation_id"], session=session)
        if (binding != {"owner": row["owner"], **asdict(self.identity)}
                or row["profile_digest"] != self.profile_digest
                or row["revision_id"] != self.identity.revision_id or row["volume_id"] != self.identity.volume_id):
            raise RunConflict("运行实例与会话绑定不匹配")

    async def start(self, actor, request_id, message, cid, check_empty: Callable[[int], Awaitable[None]]):
        async with _write() as session:
            if cid is not None:
                await _check_owner(session, cid, actor)
            prior = await _reserve(session, actor, request_id, "chat", {"message": message})
            if prior:
                row = await _row(session, prior.run_id)
                if (cid is not None and cid != row["conversation_id"]) or row["owner"] != actor:
                    raise RunConflict("请求与会话不匹配")
                return prior
            if cid is not None:
                raise RunConflict("Enterprise 会话只接受一次新轮次")
            cid = await repository.create_conversation(actor, binding=asdict(self.identity), session=session)
            await check_empty(cid)
            mid = await repository.append_message(cid, "user", content=message, session=session)
            row = {"id": str(uuid4()), "owner": actor, "conversation_id": cid, "message_id": mid,
                   "revision_id": self.identity.revision_id, "volume_id": self.identity.volume_id,
                   "profile_digest": self.profile_digest, "status": "queued", "last_seq": 0}
            await session.execute(insert(runs).values(**row))
            receipt = Receipt(row["id"])
            await _record(session, actor, request_id, receipt)
            await _append(session, row, [status_frame("queued")])
            return receipt

    async def read(self, run_id, owner, *, after=None):
        async with base.async_session() as session:
            row = await _row(session, run_id)
            if row["owner"] != owner:
                raise RunNotFound()
            await _check_owner(session, row["conversation_id"], owner)
            binding = await repository.conversation_binding(row["conversation_id"], session=session)
            if not binding or binding["owner"] != owner or binding["checkpoint_format"] != "enterprise-v1":
                raise RunNotFound()
            batch = []
            if after is not None:
                batch = list((await session.execute(select(events).where(
                    events.c.run_id == run_id, events.c.seq > after, events.c.seq <= row["last_seq"]
                ).order_by(events.c.seq).limit(128))).mappings())
            return row, batch

    async def approval_summary(self, run_id, interrupt_id):
        """Project only the information needed to decide a specific pending approval."""
        async with base.async_session() as session:
            row = await _row(session, run_id)
            pause = row["pause"] or {}
            if (row["status"] != "paused" or pause.get("kind") != "tool_approval"
                    or pause.get("interrupt_id") != interrupt_id or pause.get("tool") != "task"):
                raise RunNotFound()
            try:
                await self.check_binding(session, row)
            except RunConflict as error:
                raise RunNotFound() from error
            return {"run_id": run_id, "conversation_id": row["conversation_id"],
                    "interrupt_id": interrupt_id, "kind": "tool_approval", "tool": "task",
                    "allowed_decisions": ["approve", "reject"]}

    async def claim(self, instance_id):
        async with _write() as session:
            row = (await session.execute(select(runs).where(*self._local(), runs.c.status == "queued")
                                         .order_by(runs.c.created_at, runs.c.id).limit(1).with_for_update())).mappings().first()
            if row is None:
                return None
            changes = {"status": "running", "attempt": str(uuid4()), "instance_id": instance_id}
            await _append(session, row, [status_frame("running")], **changes)
            return {**row, **changes}

    async def input(self, run):
        async with base.async_session() as session:
            await self.check_binding(session, run)
            message = await session.get(Message, run["message_id"])
            if not message or message.conversation_id != run["conversation_id"] or message.role != "user" or not message.content:
                raise RunConflict("用户消息锚点不匹配")
            return message.content

    async def resume(self, actor, request_id, run_id, cid, interrupt_id, kind, value, check_pause):
        async with _write() as session:
            prior = await _reserve(session, actor, request_id, "resume", {
                "run_id": run_id, "cid": cid, "interrupt_id": interrupt_id, "kind": kind, "value": value,
            })
            row = await _row(session, run_id, lock=True)
            review = kind == "tool_approval"
            if row["conversation_id"] != cid or (not review and row["owner"] != actor):
                raise RunNotFound()
            await self.check_binding(session, row)
            if prior:
                return prior
            pause = row["pause"] or {}
            if row["status"] != "paused" or pause.get("kind") != kind or pause.get("interrupt_id") != interrupt_id:
                raise RunConflict("该中断已过期或与恢复操作不匹配")
            await check_pause(row, value)
            receipt = Receipt(run_id, row["last_seq"])
            await _record(session, actor, request_id, receipt, interrupt_id=interrupt_id,
                          decision=value["decisions"][0]["type"] if review else None)
            await _append(session, row, [status_frame("queued")], status="queued", pending={"value": value})
            return receipt

    async def cancel(self, actor, request_id, run_id):
        async with _write() as session:
            prior = await _reserve(session, actor, request_id, "cancel", {"run_id": run_id})
            row = await _row(session, run_id, lock=True)
            if row["owner"] != actor:
                raise RunNotFound()
            await self.check_binding(session, row)
            status = row["status"]
            if prior:
                return status
            await _record(session, actor, request_id, Receipt(run_id))
            if status in {"paused", "queued"}:
                status = "cancelled"
                await _append(session, row, [status_frame(status)], status=status, pending=None, pause=None)
            elif status == "running":
                status = "cancelling"
                await _append(session, row, [status_frame(status)], status=status)
            return status

    async def cancel_requested(self, run):
        async with base.async_session() as session:
            row = await _row(session, run["id"])
            return row["status"] == "cancelling" and row["attempt"] == run["attempt"]

    async def ready(self):
        async with base.async_session() as session:
            await session.execute(select(runs.c.id).limit(1))

    async def tool_events(self, run, frames):
        async with _write() as session:
            row = await _row(session, run["id"], lock=True)
            if row["attempt"] == run["attempt"] and row["status"] == "running":
                await _append(session, row, frames)

    async def finish(self, run, status, *, frames=(), result=None, pause=None, proof=None, error=None):
        async with _write() as session:
            row = await _row(session, run["id"], lock=True)
            if row["attempt"] != run["attempt"] or row["status"] not in {"running", "cancelling"}:
                return
            if row["status"] == "cancelling":
                status, frames, result, pause = "unknown", (), None, None
                error = {"code": "EXECUTION_UNKNOWN", "message": "执行中取消，结果未确认"}
            public = [status_frame(status), *frames]
            if error:
                public.append(("error", error))
            await _append(session, row, public, status=status, result=result, pause=pause,
                          proof=proof if proof is not None else row["proof"], error=error, pending=None)

    async def recover(self):
        async with _write() as session:
            rows = (await session.execute(select(runs).where(*self._local(), runs.c.status.in_(("running", "cancelling")))
                                          .with_for_update())).mappings().all()
            error = {"code": "EXECUTION_UNKNOWN", "message": "进程中断，未找到持久执行回执"}
            for row in rows:
                await _append(session, row, [status_frame("unknown"), ("error", error)],
                              status="unknown", error=error, pause=None, pending=None)
