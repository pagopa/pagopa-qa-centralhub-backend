"""test lifecycle: requirements traceability (BRD/SRS requirements, documents, links, syncs)

Revision ID: 0047
Revises: 0046
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ENUM, JSONB, UUID

from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None

S = "qachub"

_ENUMS = {
    "tl_document_kind": ("brd", "srs"),
    "tl_requirement_kind": ("brd", "srs"),
    "tl_requirement_importance": ("must", "should", "could", "wont"),
    "tl_requirement_origin": ("document", "manual"),
    "tl_requirement_doc_state": ("in_sync", "changed", "missing_in_document"),
}


def _enum(name: str) -> ENUM:
    return ENUM(*_ENUMS[name], name=name, schema=S, create_type=False)


def _pk() -> sa.Column:
    return sa.Column("id", UUID(as_uuid=True), primary_key=True)


def _created() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    for name, values in _ENUMS.items():
        ENUM(*values, name=name, schema=S).create(op.get_bind(), checkfirst=True)

    op.add_column("tl_scopes", sa.Column("requirement_prefix", sa.String(32)), schema=S)
    op.add_column("tl_scopes", sa.Column("reference_env", sa.String(8)), schema=S)
    op.create_check_constraint(
        "ck_tl_scopes_reference_env",
        "tl_scopes",
        "reference_env IS NULL OR reference_env IN ('DEV', 'UAT', 'PROD')",
        schema=S,
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_tl_scopes_requirement_prefix_lower ON {S}.tl_scopes "
        "(lower(requirement_prefix)) WHERE requirement_prefix IS NOT NULL"
    )

    op.create_table(
        "tl_requirement_documents",
        _pk(),
        sa.Column(
            "scope_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tl_scopes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", _enum("tl_document_kind"), nullable=False),
        sa.Column("url", sa.String(1024), nullable=False),
        sa.Column("confluence_page_id", sa.String(32)),
        sa.Column("title", sa.String(500)),
        sa.Column("doc_version", sa.Integer),
        sa.Column("last_synced_at", sa.DateTime(timezone=True)),
        sa.Column("last_synced_by", sa.String(255)),
        _created(),
        schema=S,
    )
    op.create_index(
        "ix_tl_requirement_documents_scope", "tl_requirement_documents", ["scope_id"], schema=S
    )

    op.create_table(
        "tl_requirements",
        _pk(),
        sa.Column(
            "scope_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tl_scopes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tl_requirement_documents.id", ondelete="SET NULL"),
        ),
        sa.Column("kind", _enum("tl_requirement_kind"), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("doc_ref", sa.String(128)),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("notes", sa.Text, nullable=False, server_default=""),
        sa.Column("importance", _enum("tl_requirement_importance"), nullable=False),
        sa.Column("req_type", sa.String(2)),
        sa.Column("jira_issue", sa.String(64)),
        sa.Column("origin", _enum("tl_requirement_origin"), nullable=False),
        sa.Column("doc_state", _enum("tl_requirement_doc_state")),
        sa.Column("content_hash", sa.String(64)),
        sa.Column("testable", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("waiver_reason", sa.Text),
        sa.Column("review_needed", sa.Boolean, nullable=False, server_default=sa.text("false")),
        _created(),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        schema=S,
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_tl_requirements_code_lower ON {S}.tl_requirements (lower(code))"
    )
    op.create_index("ix_tl_requirements_scope", "tl_requirements", ["scope_id"], schema=S)

    op.create_table(
        "tl_requirement_links",
        _pk(),
        sa.Column(
            "srs_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tl_requirements.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "brd_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tl_requirements.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.UniqueConstraint("srs_id", "brd_id", name="uq_tl_requirement_links_pair"),
        schema=S,
    )

    op.create_table(
        "tl_requirement_syncs",
        _pk(),
        sa.Column(
            "scope_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tl_scopes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tl_requirement_documents.id", ondelete="SET NULL"),
        ),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("diff", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True)),
        _created(),
        schema=S,
    )
    op.create_index("ix_tl_requirement_syncs_scope", "tl_requirement_syncs", ["scope_id"], schema=S)


def downgrade() -> None:
    op.drop_table("tl_requirement_syncs", schema=S)
    op.drop_table("tl_requirement_links", schema=S)
    op.drop_table("tl_requirements", schema=S)
    op.drop_table("tl_requirement_documents", schema=S)
    op.execute(f"DROP INDEX IF EXISTS {S}.uq_tl_scopes_requirement_prefix_lower")
    op.drop_constraint("ck_tl_scopes_reference_env", "tl_scopes", schema=S)
    op.drop_column("tl_scopes", "reference_env", schema=S)
    op.drop_column("tl_scopes", "requirement_prefix", schema=S)
    for name in reversed(list(_ENUMS)):
        op.execute(f"DROP TYPE IF EXISTS {S}.{name}")
