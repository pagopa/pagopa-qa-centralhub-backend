# ruff: noqa: S101
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_lifecycle import (
    TlRequirement,
    TlRequirementImportance,
    TlRequirementKind,
    TlRequirementOrigin,
    TlScope,
    TlTestObject,
)
from tests._db import TestSession


@pytest.fixture
async def db() -> AsyncIterator[AsyncSession]:
    prefix = f"TO{uuid.uuid4().hex[:8]}"
    async with TestSession() as session:
        session.info["prefix"] = prefix
        yield session
        await session.rollback()
    async with TestSession() as session:
        await session.execute(delete(TlScope).where(TlScope.code.like(f"{prefix}%")))
        await session.execute(delete(TlTestObject).where(TlTestObject.name.like(f"{prefix}%")))
        await session.commit()


async def test_test_object_name_is_unique_case_insensitive(db: AsyncSession) -> None:
    name = f"{db.info['prefix']}-POS"
    db.add(TlTestObject(name=name))
    await db.commit()
    db.add(TlTestObject(name=name.lower()))
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_reference_env_check(db: AsyncSession) -> None:
    prefix = db.info["prefix"]
    for env in ("ALL", "DEV", None):
        db.add(TlTestObject(name=f"{prefix}-{env}", reference_env=env))
    await db.commit()
    db.add(TlTestObject(name=f"{prefix}-bad", reference_env="FOO"))
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_deleting_test_object_cascades_requirements(db: AsyncSession) -> None:
    prefix = db.info["prefix"]
    obj = TlTestObject(name=f"{prefix}-cascade")
    db.add(obj)
    await db.flush()
    db.add(
        TlRequirement(
            test_object_id=obj.id,
            kind=TlRequirementKind.BRD,
            code=f"{prefix}-1_BRD_01",
            title="t",
            importance=TlRequirementImportance.MUST,
            origin=TlRequirementOrigin.MANUAL,
        )
    )
    await db.commit()
    await db.delete(obj)
    await db.commit()
    left = (
        (await db.execute(select(TlRequirement).where(TlRequirement.code == f"{prefix}-1_BRD_01")))
        .scalars()
        .all()
    )
    assert left == []


async def test_deleting_test_object_nulls_scope_link(db: AsyncSession) -> None:
    prefix = db.info["prefix"]
    obj = TlTestObject(name=f"{prefix}-link")
    db.add(obj)
    await db.flush()
    scope = TlScope(code=f"{prefix}s", name="S", test_object_id=obj.id)
    db.add(scope)
    await db.commit()
    await db.delete(obj)
    await db.commit()
    await db.refresh(scope)
    assert scope.test_object_id is None


def test_scope_has_no_prefix_columns() -> None:
    for column in ("requirement_prefix", "requirement_scope_id", "reference_env"):
        assert not hasattr(TlScope, column)
