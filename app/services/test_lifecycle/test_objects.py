"""Traceability objects (`tl_test_objects`): what requirements, documents and scopes belong to.

A traceability object has a free name (ODP, FDR3...). Its results come from the test suites of
its linked scopes (see `result_suites`): the name of the object does not have to match any suite.

A name is a *candidate* when it appears in the test suites, in the Status Page applications, or
already has a row here. Picking a candidate that has no row yet (a scope linked to it through the
old API) creates the row.
"""

from __future__ import annotations

import uuid
from typing import Any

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


class TestObjectInUseError(Exception):
    """The object still has scopes, requirements or documents: it cannot be deleted."""

    __test__ = False


class TestObjectExistsError(Exception):
    """A test object with that name (case ignored) already exists."""

    __test__ = False


async def _scope_counts(db: AsyncSession) -> dict[uuid.UUID, int]:
    rows = await db.execute(
        select(TlScope.test_object_id, func.count())
        .where(TlScope.test_object_id.is_not(None))
        .group_by(TlScope.test_object_id)
    )
    return {oid: n for oid, n in rows.all()}


async def _suite_names(db: AsyncSession) -> list[str]:
    return list((await db.execute(select(TestSuite.test_object).distinct())).scalars())


def _row_out(
    row: TlTestObject, counts: dict[uuid.UUID, int], run_names: set[str]
) -> TlTestObjectOut:
    return TlTestObjectOut(
        id=row.id,
        name=row.name,
        scope_count=counts.get(row.id, 0),
        reference_env=row.reference_env,
        has_runs=row.name.lower() in run_names,
    )


async def list_candidates(db: AsyncSession) -> list[TlTestObjectOut]:
    """Known names, de-duplicated case-insensitively; an existing row's spelling wins."""
    counts = await _scope_counts(db)
    suite_names = await _suite_names(db)
    run_names = {n.strip().lower() for n in suite_names if n}
    out: dict[str, TlTestObjectOut] = {}
    for row in (await db.execute(select(TlTestObject))).scalars():
        out[row.name.lower()] = _row_out(row, counts, run_names)
    names = list(suite_names)
    names += list(
        (
            await db.execute(
                select(SpApplication.test_object).where(SpApplication.test_object.is_not(None))
            )
        ).scalars()
    )
    for name in sorted({n.strip() for n in names if n and n.strip()}, key=str.lower):
        out.setdefault(name.lower(), TlTestObjectOut(name=name, has_runs=name.lower() in run_names))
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
    run_names = {n.strip().lower() for n in await _suite_names(db) if n}
    return _row_out(row, await _scope_counts(db), run_names)


async def declare(db: AsyncSession, name: str) -> TlTestObjectOut:
    """Creates an empty traceability object (the name is validated by the schema)."""
    if await get_by_name(db, name) is not None:
        raise TestObjectExistsError(name)
    row = TlTestObject(name=name)
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:  # declared concurrently
        await db.rollback()
        raise TestObjectExistsError(name) from exc
    return await _out(db, row)


async def update(
    db: AsyncSession, test_object_id: uuid.UUID, fields: dict[str, Any]
) -> TlTestObjectOut:
    """Applies the fields sent. A new `name` renames the object, or merges it into the existing
    one with that name: scopes, requirements, documents and syncs move over."""
    row = await db.get(TlTestObject, test_object_id)
    if row is None:
        raise TestObjectNotFoundError(str(test_object_id))
    if fields.get("name"):
        existing = await get_by_name(db, fields["name"])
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
            row.name = fields["name"]
    if "reference_env" in fields:
        row.reference_env = fields["reference_env"]
    await db.commit()
    return await _out(db, row)


async def delete(db: AsyncSession, test_object_id: uuid.UUID) -> None:
    """Deletes an object that has no scope, requirement nor document (e.g. a misspelt one)."""
    row = await db.get(TlTestObject, test_object_id)
    if row is None:
        raise TestObjectNotFoundError(str(test_object_id))
    for column in (
        TlScope.test_object_id,
        TlRequirement.test_object_id,
        TlRequirementDocument.test_object_id,
    ):
        if (await db.execute(select(column).where(column == row.id).limit(1))).first():
            raise TestObjectInUseError(str(test_object_id))
    await db.delete(row)
    await db.commit()
