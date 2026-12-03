"""Separate metadata: job migrations must never create/drop application tables."""
from sqlalchemy import Double, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class JobBase(DeclarativeBase):
    pass


class JobRun(JobBase):
    __tablename__ = "job_runs"
    __table_args__ = (UniqueConstraint("requested_by", "idempotency_key", name="uq_job_request"),)
    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), index=True)
    spec_digest: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), index=True)
    desired_action: Mapped[str] = mapped_column(String(8), default="run")
    owner: Mapped[str | None] = mapped_column(String(32), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=0)
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[float] = mapped_column(Double)
    started_at: Mapped[float | None] = mapped_column(Double, nullable=True)
    finished_at: Mapped[float | None] = mapped_column(Double, nullable=True)
    heartbeat_at: Mapped[float | None] = mapped_column(Double, nullable=True)
    dispatch_after: Mapped[float] = mapped_column(Double, default=0)
    returncode: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cancelled_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class JobControl(JobBase):
    __tablename__ = "job_control"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    active_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    controller_owner: Mapped[str | None] = mapped_column(String(32), nullable=True)
    controller_until: Mapped[float] = mapped_column(Double, default=0)
    controller_seen: Mapped[float | None] = mapped_column(Double, nullable=True)
