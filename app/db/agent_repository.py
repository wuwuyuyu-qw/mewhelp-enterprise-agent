"""Append-only drafts, serialized by an Agent row; never loads an execution graph."""
import time
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.job_database import validate_target
from app.db.agent_models import AgentBase, AgentDefinition, AgentRevision
from app.schemas.agent_registry import AgentConfig, CreateRevision


class AgentNotFound(Exception):
    pass


class RevisionConflict(Exception):
    pass


class AgentRepository:
    def __init__(self, url: str, target: str = "", *, test_sqlite: bool = False):
        self.sqlite = test_sqlite and url.startswith("sqlite+aiosqlite:///")
        if not self.sqlite:
            validate_target(url, target)
        self.engine = create_async_engine(url, poolclass=NullPool,
                                          connect_args={"timeout": 15} if self.sqlite else {"connect_timeout": 3})
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def close(self):
        await self.engine.dispose()

    async def initialize(self):
        """Explicit migration only. No automatic DDL in API or application startup."""
        async with self.engine.begin() as conn:
            await conn.run_sync(AgentBase.metadata.create_all)
            for operation in ("UPDATE", "DELETE"):
                name = "agent_revision_no_" + operation.lower()
                if self.sqlite:
                    await conn.execute(text(f"CREATE TRIGGER IF NOT EXISTS {name} BEFORE {operation} "
                                            "ON agent_config_revisions BEGIN SELECT RAISE(ABORT, 'immutable revision'); END"))
                else:
                    exists = await conn.scalar(text("SELECT COUNT(*) FROM information_schema.TRIGGERS "
                                                    "WHERE TRIGGER_SCHEMA=DATABASE() AND TRIGGER_NAME=:name"), {"name": name})
                    if not exists:
                        await conn.execute(text(f"CREATE TRIGGER {name} BEFORE {operation} ON agent_config_revisions "
                                                "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='immutable revision'"))

    async def register(self, actor: str):
        async with self.sessions.begin() as session:
            insert = sqlite_insert if self.sqlite else mysql_insert
            statement = insert(AgentDefinition).values(id="mewhelp", registered_by=actor,
                                                       registered_at=int(time.time()), next_version=1)
            statement = (statement.on_conflict_do_nothing(index_elements=["id"]) if self.sqlite
                         else statement.on_duplicate_key_update(id=AgentDefinition.id))
            await session.execute(statement)
            row = await session.get(AgentDefinition, "mewhelp")
            return self.definition(row)

    @staticmethod
    def definition(row):
        return {"id": row.id, "name": "MewHelp", "framework": "LangGraph",
                "registered_by": row.registered_by, "registered_at": row.registered_at,
                "activation_supported": False}

    async def list_agents(self):
        async with self.sessions() as session:
            rows = await session.scalars(select(AgentDefinition))
            return [self.definition(row) for row in rows]

    @staticmethod
    def revision(row):
        # Revalidate before returning stored data: never expose arbitrary persisted JSON.
        config = AgentConfig.model_validate(row.config)
        if row.digest != config.digest() or row.schema_version != 1 or row.status != "draft":
            raise RevisionConflict("stored revision failed integrity check")
        return {"id": row.id, "agent_id": row.agent_id, "version": row.version,
                "schema_version": row.schema_version, "status": row.status,
                "config": config.model_dump(), "digest": row.digest,
                "base_revision_id": row.base_revision_id, "created_by": row.created_by,
                "created_at": row.created_at}

    async def create_revision(self, body: CreateRevision, actor: str):
        base = str(body.base_revision_id) if body.base_revision_id else None
        async with self.sessions.begin() as session:
            if self.sqlite:
                await session.execute(text("BEGIN IMMEDIATE"))
            agent = await session.scalar(select(AgentDefinition).where(AgentDefinition.id == "mewhelp").with_for_update())
            if agent is None:
                raise AgentNotFound()
            previous = await session.scalar(select(AgentRevision).where(
                AgentRevision.agent_id == agent.id, AgentRevision.created_by == actor,
                AgentRevision.request_id == str(body.request_id)))
            if previous:
                if previous.digest != body.config.digest() or previous.base_revision_id != base:
                    raise RevisionConflict("request_id already used for a different draft")
                return self.revision(previous)
            if base and await session.get(AgentRevision, base) is None:
                raise AgentNotFound()
            row = AgentRevision(id=str(uuid4()), agent_id=agent.id, version=agent.next_version,
                                schema_version=1, status="draft", config=body.config.model_dump(),
                                digest=body.config.digest(), base_revision_id=base,
                                request_id=str(body.request_id), created_by=actor, created_at=int(time.time()))
            agent.next_version += 1
            session.add(row)
            await session.flush()
            return self.revision(row)

    async def get_revision(self, revision_id: str):
        async with self.sessions() as session:
            row = await session.get(AgentRevision, revision_id)
            if row is None:
                raise AgentNotFound()
            return self.revision(row)

    async def history(self, before: int | None = None, limit: int = 20):
        async with self.sessions() as session:
            if await session.get(AgentDefinition, "mewhelp") is None:
                raise AgentNotFound()
            query = select(AgentRevision).where(AgentRevision.agent_id == "mewhelp")
            if before is not None:
                query = query.where(AgentRevision.version < before)
            rows = list(await session.scalars(query.order_by(AgentRevision.version.desc()).limit(limit + 1)))
            return {"revisions": [self.revision(row) for row in rows[:limit]], "has_more": len(rows) > limit}
