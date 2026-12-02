# ruff: noqa: S608
"""test lifecycle: requirements, documents and syncs belong to a test object

The initiative prefix and the scope link of 0047/0048 move away from the scope: a scope is linked to
a test object (component under test); initiatives are derived from the imported documents.

Revision ID: 0049
Revises: 0048
Create Date: 2026-11-30
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None

S = "qachub"
_TABLES = ("tl_requirement_documents", "tl_requirements", "tl_requirement_syncs")

# a scope that already carries traceability data (or a prefix) becomes a test object
_HAS_DATA = f"""(
    s.requirement_prefix IS NOT NULL
    OR EXISTS (SELECT 1 FROM {S}.tl_requirements x WHERE x.scope_id = s.id)
    OR EXISTS (SELECT 1 FROM {S}.tl_requirement_documents x WHERE x.scope_id = s.id)
    OR EXISTS (SELECT 1 FROM {S}.tl_requirement_syncs x WHERE x.scope_id = s.id)
)"""


def _fk(column: str, table: str) -> sa.Column:
    return sa.Column(
        column,
        UUID(as_uuid=True),
        sa.ForeignKey(f"{S}.{table}.id", ondelete="CASCADE"),
        nullable=True,
    )


def upgrade() -> None:
    op.create_table(
        "tl_test_objects",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("reference_env", sa.String(8)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "reference_env IS NULL OR reference_env IN ('DEV', 'UAT', 'PROD', 'ALL')",
            name="ck_tl_test_objects_reference_env",
        ),
        schema=S,
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_tl_test_objects_name_lower ON {S}.tl_test_objects (lower(name))"
    )

    op.add_column(
        "tl_scopes",
        sa.Column(
            "test_object_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tl_test_objects.id", ondelete="SET NULL"),
        ),
        schema=S,
    )
    for table in _TABLES:
        op.add_column(table, _fk("test_object_id", "tl_test_objects"), schema=S)
    op.add_column("tl_requirement_documents", sa.Column("initiative", sa.String(32)), schema=S)

    # one test object per distinct scope name that has traceability data; the spelling of a test
    # suite with the same name wins, so results (matched by test object name) are found
    op.execute(
        f"""
        INSERT INTO {S}.tl_test_objects (id, name, reference_env)
        SELECT gen_random_uuid(), name, reference_env FROM (
            SELECT DISTINCT ON (lower(s.name))
                COALESCE(
                    (SELECT t.test_object FROM {S}.test_suites t
                     WHERE lower(t.test_object) = lower(s.name) LIMIT 1),
                    s.name
                ) AS name,
                s.reference_env
            FROM {S}.tl_scopes s WHERE {_HAS_DATA}
            ORDER BY lower(s.name), (s.reference_env IS NULL), s.code
        ) t
        """
    )
    op.execute(
        f"""
        UPDATE {S}.tl_scopes s SET test_object_id = o.id
        FROM {S}.tl_test_objects o WHERE lower(o.name) = lower(s.name) AND {_HAS_DATA}
        """
    )
    # a scope that pointed to an initiative counts for the same test object
    op.execute(
        f"""
        UPDATE {S}.tl_scopes s SET test_object_id = t.test_object_id
        FROM {S}.tl_scopes t WHERE s.requirement_scope_id = t.id AND t.test_object_id IS NOT NULL
        """
    )
    for table in _TABLES:
        op.execute(
            f"UPDATE {S}.{table} x SET test_object_id = s.test_object_id "
            f"FROM {S}.tl_scopes s WHERE x.scope_id = s.id"
        )
    op.execute(
        f"""
        UPDATE {S}.tl_requirement_documents d SET initiative = s.requirement_prefix
        FROM {S}.tl_scopes s WHERE d.scope_id = s.id
        """
    )

    for table in _TABLES:
        op.alter_column(table, "test_object_id", nullable=False, schema=S)
    op.create_index(
        "ix_tl_requirement_documents_test_object",
        "tl_requirement_documents",
        ["test_object_id"],
        schema=S,
    )
    op.create_index(
        "ix_tl_requirements_test_object", "tl_requirements", ["test_object_id"], schema=S
    )
    op.create_index(
        "ix_tl_requirement_syncs_test_object", "tl_requirement_syncs", ["test_object_id"], schema=S
    )

    op.drop_index("ix_tl_requirement_documents_scope", "tl_requirement_documents", schema=S)
    op.drop_index("ix_tl_requirements_scope", "tl_requirements", schema=S)
    op.drop_index("ix_tl_requirement_syncs_scope", "tl_requirement_syncs", schema=S)
    for table in _TABLES:
        op.drop_column(table, "scope_id", schema=S)

    op.drop_constraint("ck_tl_scopes_pointer_without_prefix", "tl_scopes", schema=S)
    op.drop_constraint("ck_tl_scopes_requirement_scope_not_self", "tl_scopes", schema=S)
    op.drop_constraint("ck_tl_scopes_reference_env", "tl_scopes", schema=S)
    op.execute(f"DROP INDEX IF EXISTS {S}.uq_tl_scopes_requirement_prefix_lower")
    op.drop_column("tl_scopes", "requirement_scope_id", schema=S)
    op.drop_column("tl_scopes", "requirement_prefix", schema=S)
    op.drop_column("tl_scopes", "reference_env", schema=S)


def downgrade() -> None:
    op.add_column("tl_scopes", sa.Column("requirement_prefix", sa.String(32)), schema=S)
    op.add_column("tl_scopes", sa.Column("reference_env", sa.String(8)), schema=S)
    op.add_column(
        "tl_scopes",
        sa.Column(
            "requirement_scope_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{S}.tl_scopes.id", ondelete="SET NULL"),
        ),
        schema=S,
    )
    for table in _TABLES:
        op.add_column(table, _fk("scope_id", "tl_scopes"), schema=S)

    # best effort: the first scope (by code) of a test object becomes its initiative scope
    op.execute(
        f"""
        CREATE TEMP TABLE _anchor ON COMMIT DROP AS
        SELECT DISTINCT ON (test_object_id) id, test_object_id
        FROM {S}.tl_scopes WHERE test_object_id IS NOT NULL ORDER BY test_object_id, code
        """
    )
    for table in _TABLES:
        op.execute(
            f"UPDATE {S}.{table} x SET scope_id = a.id FROM _anchor a "
            f"WHERE x.test_object_id = a.test_object_id"
        )
        op.execute(f"DELETE FROM {S}.{table} WHERE scope_id IS NULL")
        op.alter_column(table, "scope_id", nullable=False, schema=S)
    op.execute(
        f"""
        UPDATE {S}.tl_scopes s SET requirement_prefix = d.initiative
        FROM _anchor a, (
            SELECT DISTINCT ON (test_object_id) test_object_id, initiative
            FROM {S}.tl_requirement_documents WHERE initiative IS NOT NULL
            ORDER BY test_object_id, created_at
        ) d
        WHERE s.id = a.id AND a.test_object_id = d.test_object_id
        """
    )
    op.execute(
        f"""
        UPDATE {S}.tl_scopes s SET reference_env = o.reference_env
        FROM _anchor a, {S}.tl_test_objects o
        WHERE s.id = a.id AND o.id = a.test_object_id AND o.reference_env IN ('DEV','UAT','PROD')
        """
    )
    op.execute(
        f"""
        UPDATE {S}.tl_scopes s SET requirement_scope_id = a.id
        FROM _anchor a JOIN {S}.tl_scopes p ON p.id = a.id
        WHERE s.test_object_id = a.test_object_id AND s.id <> a.id
          AND p.requirement_prefix IS NOT NULL
        """
    )

    op.create_index(
        "ix_tl_requirement_documents_scope", "tl_requirement_documents", ["scope_id"], schema=S
    )
    op.create_index("ix_tl_requirements_scope", "tl_requirements", ["scope_id"], schema=S)
    op.create_index("ix_tl_requirement_syncs_scope", "tl_requirement_syncs", ["scope_id"], schema=S)
    op.execute(
        f"CREATE UNIQUE INDEX uq_tl_scopes_requirement_prefix_lower ON {S}.tl_scopes "
        "(lower(requirement_prefix)) WHERE requirement_prefix IS NOT NULL"
    )
    op.create_check_constraint(
        "ck_tl_scopes_reference_env",
        "tl_scopes",
        "reference_env IS NULL OR reference_env IN ('DEV', 'UAT', 'PROD')",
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

    op.drop_index("ix_tl_requirement_documents_test_object", "tl_requirement_documents", schema=S)
    op.drop_index("ix_tl_requirements_test_object", "tl_requirements", schema=S)
    op.drop_index("ix_tl_requirement_syncs_test_object", "tl_requirement_syncs", schema=S)
    op.drop_column("tl_requirement_documents", "initiative", schema=S)
    for table in _TABLES:
        op.drop_column(table, "test_object_id", schema=S)
    op.drop_column("tl_scopes", "test_object_id", schema=S)
    op.drop_table("tl_test_objects", schema=S)
