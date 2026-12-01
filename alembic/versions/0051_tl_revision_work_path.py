"""test lifecycle: path of the feature file on the working branch as of the last sync

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-01
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None

S = "qachub"


def upgrade() -> None:
    op.add_column("tl_feature_revisions", sa.Column("work_path", sa.String(500)), schema=S)


def downgrade() -> None:
    op.drop_column("tl_feature_revisions", "work_path", schema=S)
