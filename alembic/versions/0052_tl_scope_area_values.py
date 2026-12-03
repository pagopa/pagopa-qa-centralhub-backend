"""test lifecycle: scope areas limited to Core / Touchpoint, empty team owner = the area

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-03
"""

from __future__ import annotations

from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None

S = "qachub"


def upgrade() -> None:
    # the only areas served: other values (none expected) are cleared and asked at the next edit
    op.execute(
        f"""
        UPDATE {S}.tl_scopes SET area = CASE lower(btrim(area))
            WHEN 'core' THEN 'Core'
            WHEN 'touchpoint' THEN 'Touchpoint'
            ELSE NULL
        END
        WHERE area IS NOT NULL
        """
    )
    # an empty team owner means "the same as the area"
    op.execute(
        f"""
        UPDATE {S}.tl_scopes SET owner_team = area
        WHERE (owner_team IS NULL OR btrim(owner_team) = '') AND area IS NOT NULL
        """
    )


def downgrade() -> None:
    pass  # data only: the previous values are not kept
