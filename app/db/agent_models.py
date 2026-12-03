"""Independent metadata: migrations never enumerate business or job tables."""
from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class AgentBase(DeclarativeBase):
    pass


class AgentDefinition(AgentBase):
    __tablename__ = "agent_definitions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    registered_by: Mapped[str] = mapped_column(String(64))
    registered_at: Mapped[int] = mapped_column(BigInteger)
    next_version: Mapped[int] = mapped_column(Integer, default=1)
    __table_args__ = (CheckConstraint("id = 'mewhelp'"),)


class AgentRevision(AgentBase):
    __tablename__ = "agent_config_revisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agent_definitions.id"))
    version: Mapped[int] = mapped_column(Integer)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    config: Mapped[dict] = mapped_column(JSON)
    digest: Mapped[str] = mapped_column(String(64))
    base_revision_id: Mapped[str | None] = mapped_column(ForeignKey("agent_config_revisions.id"))
    request_id: Mapped[str] = mapped_column(String(36))
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(BigInteger)
    __table_args__ = (UniqueConstraint("agent_id", "version"),
                      UniqueConstraint("agent_id", "created_by", "request_id"),
                      CheckConstraint("status = 'draft' AND schema_version = 1 AND version > 0"))


class AgentRelease(AgentBase):
    __tablename__ = "agent_releases"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("agent_config_revisions.id"))
    rollback_of: Mapped[str | None] = mapped_column(ForeignKey("agent_releases.id"))
    request_id: Mapped[str] = mapped_column(String(36))
    actor: Mapped[str] = mapped_column(String(64))
    digest: Mapped[str] = mapped_column(String(64))
    build: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[int] = mapped_column(BigInteger)
    started_at: Mapped[int | None] = mapped_column(BigInteger)
    finished_at: Mapped[int | None] = mapped_column(BigInteger)
    deadline: Mapped[int] = mapped_column(BigInteger)
    attempt: Mapped[str | None] = mapped_column(String(36))
    active_slot: Mapped[int | None] = mapped_column(Integer, unique=True)
    reason: Mapped[str | None] = mapped_column(String(40))
    evidence: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    __table_args__ = (UniqueConstraint("actor", "request_id"),
                      CheckConstraint("(status IN ('intent','validating') AND active_slot IS NOT NULL AND active_slot=1) OR "
                                      "(status IN ('verified','failed','unknown') AND active_slot IS NULL)"))
