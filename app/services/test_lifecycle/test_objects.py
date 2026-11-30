"""Test objects: the components under test that scopes are linked to and requirements belong to.

A name is a *candidate* when it appears in the test suites (results), in the Status Page
applications, or already has a row here. A row is created the first time a scope picks it.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy import update as sql_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.status_page import SpApplication
from app.models.test_lifecycle import (
    TlRequirement,
    TlRequirementDocument,
    TlRequirementSync,
    TlScope,
    TlTestObject,
)
from app.models.test_metrics import TestSuite
from app.schemas.test_lifecycle import TlTestObjectOut


class TestObjectUnknownError(Exception):
    """The name is not one of the candidates."""

    __test__ = False


class TestObjectNotFoundError(Exception):
    __test__ = False


async def _scope_counts(db: AsyncSession) -> dict[uuid.UUID, int]:
    rows = await db.execute(
        select(TlScope.test_object_id, func.count())
        .where(TlScope.test_object_id.is_not(None))
        .group_by(TlScope.test_object_id)
    )
    return {oid: n for oid, n in rows.all()}


async def list_candidates(db: AsyncSession) -> list[TlTestObjectOut]:
    """Known names, de-duplicated case-insensitively; an existing row's spelling wins."""
    counts = await _scope_counts(db)
    out: dict[str, TlTestObjectOut] = {}
    for row in (await db.execute(select(TlTestObject))).scalars():
        out[row.name.lower()] = TlTestObjectOut(
            id=row.id,
            name=row.name,
            scope_count=counts.get(row.id, 0),
            reference_env=row.reference_env,
        )
    names = list((await db.execute(select(TestSuite.test_object).distinct())).scalars())
    names += list(
        (
            await db.execute(
                select(SpApplication.test_object).where(SpApplication.test_object.is_not(None))
            )
        ).scalars()
    )
    for name in sorted({n.strip() for n in names if n and n.strip()}, key=str.lower):
        out.setdefault(name.lower(), TlTestObjectOut(name=name))
    return sorted(out.values(), key=lambda o: o.name.lower())


async def names_by_id(db: AsyncSession) -> dict[uuid.UUID, str]:
    return {
        oid: name
        for oid, name in (await db.execute(select(TlTestObject.id, TlTestObject.name))).all()
    }


async def get_by_name(db: AsyncSession, name: str) -> TlTestObject | None:
    return (
        await db.execute(select(TlTestObject).where(func.lower(TlTestObject.name) == name.lower()))
    ).scalar_one_or_none()


async def ensure(db: AsyncSession, name: str) -> TlTestObject:
    """The test object with that name, created if it is a candidate and has no row yet.

    The row is only added to the session: the caller commits (a failure rolls it back with the
    rest of its change).
    """
    existing = await get_by_name(db, name)
    if existing is not None:
        return existing
    candidates = {c.name.lower(): c for c in await list_candidates(db)}
    candidate = candidates.get(name.strip().lower())
    if candidate is None:
        raise TestObjectUnknownError(name)
    row = TlTestObject(name=candidate.name)
    db.add(row)
    try:
        await db.flush()
    except IntegrityError:
        # created concurrently: use the winner
        await db.rollback()
        winner = await get_by_name(db, name)
        if winner is None:
            raise
        return winner
    return row


async def _out(db: AsyncSession, row: TlTestObject) -> TlTestObjectOut:
    counts = await _scope_counts(db)
    return TlTestObjectOut(
        id=row.id,
        name=row.name,
        scope_count=counts.get(row.id, 0),
        reference_env=row.reference_env,
    )


async def update(
    db: AsyncSession, test_object_id: uuid.UUID, fields: dict[str, str | None]
) -> TlTestObjectOut:
    """Applies the fields sent. A new `name` (a candidate) renames the test object, or merges it
    into the existing one with that name: scopes, requirements, documents and syncs move over."""
    row = await db.get(TlTestObject, test_object_id)
    if row is None:
        raise TestObjectNotFoundError(str(test_object_id))
    if fields.get("name"):
        candidate = {c.name.lower(): c for c in await list_candidates(db)}.get(
            fields["name"].strip().lower()
        )
        if candidate is None:
            raise TestObjectUnknownError(fields["name"])
        existing = await get_by_name(db, candidate.name)
        if existing is not None and existing.id != row.id:
            for model, column in (
                (TlScope, TlScope.test_object_id),
                (TlRequirement, TlRequirement.test_object_id),
                (TlRequirementDocument, TlRequirementDocument.test_object_id),
                (TlRequirementSync, TlRequirementSync.test_object_id),
            ):
                await db.execute(
                    sql_update(model).where(column == row.id).values(test_object_id=existing.id)
                )
            await db.delete(row)
            row = existing
        else:
            row.name = candidate.name
    if "reference_env" in fields:
        row.reference_env = fields["reference_env"]
    await db.commit()
    return await _out(db, row)
