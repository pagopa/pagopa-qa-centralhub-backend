"""test lifecycle: results come from the suites of the linked scopes, not from result_sources

The suites of a traceability object are now derived from the root folders of its scopes, so the
list chosen by hand (added in 0054) is dropped. A downgrade restores the column empty.

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None

S = "qachub"


def upgrade() -> None:
    op.drop_column("tl_test_objects", "result_sources", schema=S)


def downgrade() -> None:
    op.add_column(
        "tl_test_objects",
        sa.Column(
            "result_sources",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        schema=S,
    )
