"""test lifecycle: a scope can contribute its scenarios to another scope's traceability

Revision ID: 0048
Revises: 0047
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None

S = "qachub"


def upgrade() -> None:
    op.add_column(
        "tl_scopes",
        sa.Column(
            "requirement_scope_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tl_scopes.id", ondelete="SET NULL"),
        ),
        schema=S,
    )
    op.create_check_constraint(
        "ck_tl_scopes_requirement_scope_not_self",
        "tl_scopes",
        "requirement_scope_id IS NULL OR requirement_scope_id <> id",
        schema=S,
    )
    op.create_check_constraint(
        "ck_tl_scopes_pointer_without_prefix",
        "tl_scopes",
        "requirement_scope_id IS NULL OR requirement_prefix IS NULL",
        schema=S,
    )


def downgrade() -> None:
    op.drop_constraint("ck_tl_scopes_pointer_without_prefix", "tl_scopes", schema=S)
    op.drop_constraint("ck_tl_scopes_requirement_scope_not_self", "tl_scopes", schema=S)
    op.drop_column("tl_scopes", "requirement_scope_id", schema=S)
