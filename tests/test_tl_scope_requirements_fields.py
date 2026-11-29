# ruff: noqa: S101, F811
"""Requirement prefix and reference environment on scopes."""

from __future__ import annotations

import uuid

from sqlalchemy import delete

from app.models.test_lifecycle import (
    TlRequirement,
    TlRequirementImportance,
    TlRequirementKind,
    TlRequirementOrigin,
    TlScope,
)
from tests._db import TestSession
from tests.test_tl_features import BASE, _use_test_db, actor, scope  # noqa: F401


def _prefix() -> str:
    return "Q" + uuid.uuid4().hex[:6].upper() + "-1"


async def _patch(client, scope_, **body):
    return await client.patch(f"{BASE}/scopes/{scope_['id']}", json=body)


async def test_prefix_and_env_are_saved_and_listed(client, scope):
    prefix = _prefix()
    resp = await _patch(client, scope, requirement_prefix=prefix, reference_env="PROD")
    assert resp.status_code == 200, resp.text
    assert resp.json()["requirement_prefix"] == prefix
    assert resp.json()["reference_env"] == "PROD"
    listed = {s["id"]: s for s in (await client.get(f"{BASE}/scopes")).json()}
    assert listed[scope["id"]]["requirement_prefix"] == prefix


async def test_invalid_prefix_and_env_are_rejected(client, scope):
    assert (await _patch(client, scope, requirement_prefix="no spaces")).status_code == 422
    assert (await _patch(client, scope, requirement_prefix="PFM")).status_code == 422
    assert (await _patch(client, scope, reference_env="STAGE")).status_code == 422


async def test_prefix_can_be_cleared_and_env_reset(client, scope):
    await _patch(client, scope, requirement_prefix=_prefix(), reference_env="UAT")
    resp = await _patch(client, scope, requirement_prefix=None, reference_env=None)
    assert resp.status_code == 200
    assert resp.json()["requirement_prefix"] is None
    assert resp.json()["reference_env"] is None


async def test_prefix_is_unique_case_insensitively(client, scope):
    prefix = _prefix()
    assert (await _patch(client, scope, requirement_prefix=prefix)).status_code == 200
    other_code = "T" + uuid.uuid4().hex[:8]
    other = (
        await client.post(
            f"{BASE}/scopes", json={"code": other_code, "name": "Other", "repo_folder": "x"}
        )
    ).json()
    try:
        resp = await _patch(client, other, requirement_prefix=prefix.lower())
        assert resp.status_code == 409
        assert resp.json()["detail"]["code"] == "scope_prefix_conflict"
    finally:
        async with TestSession() as s:
            await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(other["id"])))
            await s.commit()


async def test_prefix_is_frozen_once_the_scope_has_requirements(client, scope):
    prefix = _prefix()
    assert (await _patch(client, scope, requirement_prefix=prefix)).status_code == 200
    async with TestSession() as s:
        s.add(
            TlRequirement(
                scope_id=uuid.UUID(scope["id"]),
                kind=TlRequirementKind.BRD,
                code=f"{prefix}_BRD_01",
                title="t",
                importance=TlRequirementImportance.MUST,
                origin=TlRequirementOrigin.MANUAL,
            )
        )
        await s.commit()
    resp = await _patch(client, scope, requirement_prefix=_prefix())
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "scope_prefix_frozen"
    # the same value is not a change
    assert (await _patch(client, scope, requirement_prefix=prefix)).status_code == 200
