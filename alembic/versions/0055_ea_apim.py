"""EA Map: APIM map (products → APIs → backends), code and live

New tables only: ``ea_apim_runs``, ``ea_apim_repo_snapshots``, ``ea_apim_models``
(docs/ea-map/DESIGN-apim.md §10). Nothing of the existing EA Map changes.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ea_apim_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("trigger", sa.String(10), nullable=False),
        sa.Column("triggered_by", sa.String(255), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("stats", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint("kind IN ('code', 'live')", name="ck_ea_apim_runs_kind"),
        sa.CheckConstraint("trigger IN ('beat', 'manual')", name="ck_ea_apim_runs_trigger"),
        sa.CheckConstraint(
            "status IN ('running', 'success', 'partial', 'failed')", name="ck_ea_apim_runs_status"
        ),
    )
    op.create_index("ix_ea_apim_runs_kind_started", "ea_apim_runs", ["kind", "started_at"])

    op.create_table(
        "ea_apim_repo_snapshots",
        sa.Column("repo", sa.String(200), primary_key=True),
        sa.Column("default_branch", sa.String(200), nullable=False),
        sa.Column("head_sha", sa.String(64), nullable=False),
        sa.Column("extractor_version", sa.Integer(), nullable=False),
        sa.Column("extracted", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("errors", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "ea_apim_models",
        sa.Column("env", sa.String(10), primary_key=True),
        sa.Column("source", sa.String(10), primary_key=True),
        sa.Column("data", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("versions", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ea_apim_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("source IN ('code', 'live')", name="ck_ea_apim_models_source"),
    )


def downgrade() -> None:
    op.drop_table("ea_apim_models")
    op.drop_table("ea_apim_repo_snapshots")
    op.drop_index("ix_ea_apim_runs_kind_started", table_name="ea_apim_runs")
    op.drop_table("ea_apim_runs")
