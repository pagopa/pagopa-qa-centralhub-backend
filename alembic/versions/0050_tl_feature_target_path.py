"""test lifecycle: repository path chosen for a feature before publication

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-01
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None

S = "qachub"


def upgrade() -> None:
    op.add_column("tl_features", sa.Column("target_path", sa.String(500)), schema=S)


def downgrade() -> None:
    op.drop_column("tl_features", "target_path", schema=S)
