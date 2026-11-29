# ruff: noqa: S101
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_lifecycle import (
    TlDocumentKind,
    TlRequirement,
    TlRequirementDocState,
    TlRequirementDocument,
    TlRequirementImportance,
    TlRequirementKind,
    TlRequirementLink,
    TlRequirementOrigin,
    TlRequirementSync,
    TlScope,
)
from tests._db import TestSession


@pytest.fixture
async def db() -> AsyncIterator[AsyncSession]:
    prefix = f"R{uuid.uuid4().hex[:8]}"
    async with TestSession() as session:
        session.info["prefix"] = prefix
        yield session
        await session.rollback()
    async with TestSession() as session:
        await session.execute(delete(TlScope).where(TlScope.code.like(f"{prefix}%")))
        await session.commit()


def _req(scope_id, code: str, kind=TlRequirementKind.BRD, **extra) -> TlRequirement:
    return TlRequirement(
        scope_id=scope_id,
        kind=kind,
        code=code,
        title=extra.pop("title", "Title"),
        description=extra.pop("description", "Description"),
        importance=extra.pop("importance", TlRequirementImportance.MUST),
        origin=extra.pop("origin", TlRequirementOrigin.MANUAL),
        **extra,
    )


async def test_requirement_roundtrip_and_code_uniqueness(db: AsyncSession) -> None:
    prefix = db.info["prefix"]
    scope = TlScope(
        code=f"{prefix}a",
        name="Test scope",
        requirement_prefix=f"{prefix}-1",
        reference_env="PROD",
    )
    db.add(scope)
    await db.flush()
    document = TlRequirementDocument(
        scope_id=scope.id,
        kind=TlDocumentKind.BRD,
        url="https://example.test/wiki/pages/1/BRD",
        confluence_page_id="1",
        title="BRD",
    )
    db.add(document)
    await db.flush()
    brd = _req(
        scope.id,
        f"{prefix}-1_BRD_01",
        document_id=document.id,
        origin=TlRequirementOrigin.DOCUMENT,
        doc_state=TlRequirementDocState.IN_SYNC,
        doc_ref=f"{prefix}-1_BRD_01",
    )
    srs = _req(scope.id, f"{prefix}-1_SRS_01", kind=TlRequirementKind.SRS, req_type="F")
    db.add_all([brd, srs])
    await db.flush()
    db.add(TlRequirementLink(srs_id=srs.id, brd_id=brd.id))
    db.add(
        TlRequirementSync(
            scope_id=scope.id, document_id=document.id, actor="a@example.test", diff={}
        )
    )
    scope_id, brd_id, srs_id = scope.id, brd.id, srs.id
    await db.commit()

    stored = (
        await db.execute(select(TlRequirement).where(TlRequirement.id == brd_id))
    ).scalar_one()
    assert stored.importance == TlRequirementImportance.MUST
    assert stored.testable is True
    assert stored.review_needed is False
    assert stored.doc_state == TlRequirementDocState.IN_SYNC
    assert (await db.get(TlScope, scope_id)).requirement_prefix == f"{prefix}-1"

    # the code is unique case-insensitively across the whole table
    db.add(_req(scope_id, f"{prefix}-1_brd_01"))
    with pytest.raises(IntegrityError):
        await db.flush()
    await db.rollback()

    # a link pair is unique
    db.add(TlRequirementLink(srs_id=srs_id, brd_id=brd_id))
    with pytest.raises(IntegrityError):
        await db.flush()
    await db.rollback()

    # deleting the scope removes documents, requirements, links and syncs
    await db.execute(delete(TlScope).where(TlScope.id == scope_id))
    await db.commit()
    for model in (TlRequirementDocument, TlRequirement, TlRequirementSync):
        count = (
            await db.execute(
                select(func.count()).select_from(model).where(model.scope_id == scope_id)
            )
        ).scalar_one()
        assert count == 0
    left = (
        await db.execute(
            select(func.count())
            .select_from(TlRequirementLink)
            .where(TlRequirementLink.srs_id == srs_id)
        )
    ).scalar_one()
    assert left == 0


async def test_scope_prefix_is_unique_case_insensitively(db: AsyncSession) -> None:
    prefix = db.info["prefix"]
    db.add(TlScope(code=f"{prefix}a", name="A", requirement_prefix=f"{prefix}-9"))
    await db.flush()
    db.add(TlScope(code=f"{prefix}b", name="B", requirement_prefix=f"{prefix.lower()}-9"))
    with pytest.raises(IntegrityError):
        await db.flush()
    await db.rollback()


async def test_reference_env_is_checked(db: AsyncSession) -> None:
    prefix = db.info["prefix"]
    db.add(TlScope(code=f"{prefix}c", name="C", reference_env="STAGE"))
    with pytest.raises(IntegrityError):
        await db.flush()
    await db.rollback()
