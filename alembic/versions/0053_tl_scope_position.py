"""test lifecycle: order of the scope cards within their area (drag & drop)

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None

S = "qachub"


def upgrade() -> None:
    op.add_column("tl_scopes", sa.Column("position", sa.Integer()), schema=S)
    # the cards keep the order they had so far: by code within each area
    op.execute(
        f"""
        UPDATE {S}.tl_scopes s SET position = o.rn
        FROM (
            SELECT id, row_number() OVER (
                PARTITION BY lower(btrim(coalesce(area, ''))) ORDER BY lower(code)
            ) - 1 AS rn
            FROM {S}.tl_scopes
        ) o
        WHERE s.id = o.id
        """
    )


def downgrade() -> None:
    op.drop_column("tl_scopes", "position", schema=S)
