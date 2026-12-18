"""APIM map of the EA Map (docs/ea-map/DESIGN-apim.md §10).

Tables of their own: the APIM map never writes the tables of the EA Map, it only reads them.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.services.ea.apim.config import MODEL_SOURCES, RUN_KINDS, RUN_STATUSES, RUN_TRIGGERS


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class EaApimRun(Base):
    """One execution of the code job or of the live job."""

    __tablename__ = "ea_apim_runs"
    __table_args__ = (
        CheckConstraint(_in("kind", RUN_KINDS), name="ck_ea_apim_runs_kind"),
        CheckConstraint(_in("trigger", RUN_TRIGGERS), name="ck_ea_apim_runs_trigger"),
        CheckConstraint(_in("status", RUN_STATUSES), name="ck_ea_apim_runs_status"),
        Index("ix_ea_apim_runs_kind_started", "kind", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    trigger: Mapped[str] = mapped_column(String(10), nullable=False)
    triggered_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class EaApimRepoSnapshot(Base):
    """Extract of one repository at one commit, reused while the repository is unchanged."""

    __tablename__ = "ea_apim_repo_snapshots"

    repo: Mapped[str] = mapped_column(String(200), primary_key=True)
    default_branch: Mapped[str] = mapped_column(String(200), nullable=False)
    head_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    extractor_version: Mapped[int] = mapped_column(Integer, nullable=False)
    extracted: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    errors: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EaApimModel(Base):
    """The code model or the live dump of one environment (already masked)."""

    __tablename__ = "ea_apim_models"
    __table_args__ = (
        CheckConstraint(_in("source", MODEL_SOURCES), name="ck_ea_apim_models_source"),
    )

    env: Mapped[str] = mapped_column(String(10), primary_key=True)
    source: Mapped[str] = mapped_column(String(10), primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    versions: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ea_apim_runs.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
