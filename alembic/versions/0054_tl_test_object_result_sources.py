"""test lifecycle: the test suites whose results count for a traceability object

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None

S = "qachub"


def upgrade() -> None:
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
    # results came from the suites carrying the object's own name: they keep counting
    op.execute(
        f"""
        UPDATE {S}.tl_test_objects t SET result_sources = jsonb_build_array(s.test_object)
        FROM (
            SELECT DISTINCT ON (lower(btrim(test_object))) btrim(test_object) AS test_object
            FROM {S}.test_suites
            WHERE test_object IS NOT NULL AND btrim(test_object) <> ''
            ORDER BY lower(btrim(test_object)), btrim(test_object)
        ) s
        WHERE lower(t.name) = lower(s.test_object)
        """  # noqa: S608 - constant schema name, no user input
    )


def downgrade() -> None:
    op.drop_column("tl_test_objects", "result_sources", schema=S)
