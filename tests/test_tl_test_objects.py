# ruff: noqa: S101
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, select

from app.deps import get_db
from app.main import app
from app.models.status_page import SpApplication, SpProduct
from app.models.test_lifecycle import TlScope, TlTestObject
from app.models.test_metrics import TestSuite
from tests._db import TestSession, get_test_db

BASE = "/api/v1/test-lifecycle"


@pytest.fixture(autouse=True)
def _use_test_db():
    app.dependency_overrides[get_db] = get_test_db
    yield
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
async def tag() -> AsyncIterator[str]:
    tag = f"TO{uuid.uuid4().hex[:8]}"
    yield tag
    async with TestSession() as s:
        await s.execute(delete(TlScope).where(TlScope.code.like(f"{tag}%")))
        await s.execute(delete(TlTestObject).where(TlTestObject.name.like(f"{tag}%")))
        await s.execute(delete(TestSuite).where(TestSuite.test_object.like(f"{tag}%")))
        await s.execute(delete(SpApplication).where(SpApplication.product_key.like(f"{tag}%")))
        await s.execute(delete(SpProduct).where(SpProduct.name.like(f"{tag}%")))
        await s.commit()


async def _suite(name: str, test_type: str = "integration") -> None:
    async with TestSession() as s:
        s.add(TestSuite(test_object=name, test_type=test_type, test_object_version="1.0"))
        await s.commit()


async def _application(tag: str, test_object: str) -> None:
    async with TestSession() as s:
        product = SpProduct(name=f"{tag}-product", area="CORE")
        s.add(product)
        await s.flush()
        s.add(
            SpApplication(
                product_id=product.id,
                name=f"{tag}-app",
                product_key=f"{tag}-key",
                repository="pagopa/x",
                runtime="AKS",
                ci="GHA",
                test_object=test_object,
            )
        )
        await s.commit()


async def _candidates(client) -> list[dict]:
    resp = await client.get(f"{BASE}/test-objects")
    assert resp.status_code == 200
    return resp.json()


async def _scope(client, tag: str, suffix: str = "a", **extra):
    return await client.post(
        f"{BASE}/scopes", json={
            "area": "Core", "code": f"{tag}{suffix}", "name": f"Scope {suffix}", **extra}
    )


async def test_candidates_merge_suites_and_status_page_names(client, tag) -> None:
    await _suite(f"{tag}-suite")
    await _application(tag, f"{tag}-app")
    names = {c["name"] for c in await _candidates(client)}
    assert {f"{tag}-suite", f"{tag}-app"} <= names


async def test_candidates_dedupe_case_insensitive(client, tag) -> None:
    await _suite(f"{tag}-Pos")
    await _application(tag, f"{tag}-POS")
    matching = [c for c in await _candidates(client) if c["name"].lower() == f"{tag}-pos".lower()]
    assert len(matching) == 1


async def test_scope_create_with_test_object_creates_row_once(client, tag) -> None:
    await _suite(f"{tag}-obj")
    first = await _scope(client, tag, "a", test_object=f"{tag}-obj")
    second = await _scope(client, tag, "b", test_object=f"{tag}-OBJ")
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["test_object_id"] == second.json()["test_object_id"]
    assert first.json()["test_object"] == f"{tag}-obj"
    async with TestSession() as s:
        rows = (
            (await s.execute(select(TlTestObject).where(TlTestObject.name.like(f"{tag}%"))))
            .scalars()
            .all()
        )
    assert len(rows) == 1


async def test_two_scopes_share_one_test_object_in_candidates(client, tag) -> None:
    await _suite(f"{tag}-shared")
    await _scope(client, tag, "a", test_object=f"{tag}-shared")
    await _scope(client, tag, "b", test_object=f"{tag}-shared")
    item = next(c for c in await _candidates(client) if c["name"] == f"{tag}-shared")
    assert item["scope_count"] == 2
    assert item["id"] is not None


async def test_scope_update_changes_and_clears_test_object(client, tag) -> None:
    await _suite(f"{tag}-one")
    await _suite(f"{tag}-two")
    created = (await _scope(client, tag, "a", test_object=f"{tag}-one")).json()
    changed = await client.patch(
        f"{BASE}/scopes/{created['id']}", json={"test_object": f"{tag}-two"}
    )
    assert changed.status_code == 200
    assert changed.json()["test_object"] == f"{tag}-two"
    cleared = await client.patch(f"{BASE}/scopes/{created['id']}", json={"test_object": None})
    assert cleared.json()["test_object_id"] is None
    assert cleared.json()["test_object"] is None


async def test_unknown_test_object_name_is_422(client, tag) -> None:
    resp = await _scope(client, tag, "a", test_object=f"{tag}-nope")
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "test_object_unknown"


async def test_patch_reference_env_accepts_all_and_rejects_foo(client, tag) -> None:
    await _suite(f"{tag}-env")
    created = (await _scope(client, tag, "a", test_object=f"{tag}-env")).json()
    test_object_id = created["test_object_id"]
    ok = await client.patch(f"{BASE}/test-objects/{test_object_id}", json={"reference_env": "ALL"})
    assert ok.status_code == 200
    assert ok.json()["reference_env"] == "ALL"
    bad = await client.patch(f"{BASE}/test-objects/{test_object_id}", json={"reference_env": "FOO"})
    assert bad.status_code == 422
    missing = await client.patch(
        f"{BASE}/test-objects/{uuid.uuid4()}", json={"reference_env": "DEV"}
    )
    assert missing.status_code == 404
    cleared = await client.patch(
        f"{BASE}/test-objects/{test_object_id}", json={"reference_env": None}
    )
    assert cleared.json()["reference_env"] is None


async def test_scope_list_carries_test_object_name(client, tag) -> None:
    await _suite(f"{tag}-list")
    created = (await _scope(client, tag, "a", test_object=f"{tag}-list")).json()
    listed = {s["id"]: s for s in (await client.get(f"{BASE}/scopes")).json()}
    assert listed[created["id"]]["test_object"] == f"{tag}-list"


async def test_rename_a_test_object_to_a_candidate_keeps_its_requirements(client, tag) -> None:
    await _suite(f"{tag}-real")
    await _suite(f"{tag}-other")
    scope = (await _scope(client, tag, "a", test_object=f"{tag}-other")).json()
    test_object_id = scope["test_object_id"]
    made = await client.post(
        f"{BASE}/test-objects/{test_object_id}/requirements",
        json={"kind": "brd", "code": f"{tag}-1_BRD_01", "title": "t", "importance": "must"},
    )
    assert made.status_code == 201, made.text
    renamed = await client.patch(
        f"{BASE}/test-objects/{test_object_id}", json={"name": f"{tag}-REAL"}
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["id"] == test_object_id
    assert renamed.json()["name"] == f"{tag}-real"  # the candidate's spelling
    listed = await client.get(f"{BASE}/test-objects/{test_object_id}/requirements")
    assert [r["code"] for r in listed.json()] == [f"{tag}-1_BRD_01"]
    unknown = await client.patch(f"{BASE}/test-objects/{test_object_id}", json={"name": "nope"})
    assert unknown.status_code == 422


async def test_rename_into_an_existing_test_object_merges_the_two(client, tag) -> None:
    await _suite(f"{tag}-keep")
    await _suite(f"{tag}-old")
    keeper = (await _scope(client, tag, "a", test_object=f"{tag}-keep")).json()
    old = (await _scope(client, tag, "b", test_object=f"{tag}-old")).json()
    made = await client.post(
        f"{BASE}/test-objects/{old['test_object_id']}/requirements",
        json={"kind": "brd", "code": f"{tag}-2_BRD_01", "title": "t", "importance": "must"},
    )
    assert made.status_code == 201, made.text
    merged = await client.patch(
        f"{BASE}/test-objects/{old['test_object_id']}", json={"name": f"{tag}-keep"}
    )
    assert merged.status_code == 200, merged.text
    assert merged.json()["id"] == keeper["test_object_id"]
    listed = await client.get(f"{BASE}/test-objects/{keeper['test_object_id']}/requirements")
    assert [r["code"] for r in listed.json()] == [f"{tag}-2_BRD_01"]
    scopes = {s["id"]: s for s in (await client.get(f"{BASE}/scopes")).json()}
    assert scopes[old["id"]]["test_object_id"] == keeper["test_object_id"]
    gone = await client.get(f"{BASE}/test-objects/{old['test_object_id']}/requirements")
    assert gone.status_code == 404
