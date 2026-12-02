# ruff: noqa: S101, F811
"""Manual requirements, SRS to BRD links, waiver and acknowledgement."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import update

from app.models.test_lifecycle import (
    TlRequirement,
    TlRequirementDocState,
    TlRequirementOrigin,
)
from tests._db import TestSession
from tests.test_tl_features import BASE, _use_test_db, actor, scope  # noqa: F401
from tests.tl_test_object_fixtures import initiative  # noqa: F401


async def _create(client, initiative, kind="brd", n=1, **extra):
    prefix = initiative["prefix"]
    body = {
        "kind": kind,
        "code": f"{prefix}_{kind.upper()}_{n:02d}",
        "title": f"Requirement {n}",
        "description": "Something",
        "importance": "must",
        **extra,
    }
    return await client.post(f"{BASE}/test-objects/{initiative['test_object']['id']}/requirements", json=body)


async def test_create_and_list_a_manual_requirement(client, initiative):
    resp = await _create(client, initiative)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["origin"] == "manual"
    assert data["testable"] is True
    listed = await client.get(f"{BASE}/test-objects/{initiative['test_object']['id']}/requirements")
    assert [r["code"] for r in listed.json()] == [data["code"]]
    assert data["initiative"] == initiative["prefix"]


async def test_code_must_follow_the_standard_format_and_kind(client, initiative):
    url = f"{BASE}/test-objects/{initiative['test_object']['id']}/requirements"
    base = {"kind": "brd", "title": "t", "importance": "must"}
    bad_format = await client.post(url, json={**base, "code": f"{initiative['prefix']}_BRD_1"})
    assert bad_format.status_code == 422
    wrong_kind = await client.post(url, json={**base, "code": f"{initiative['prefix']}_SRS_01"})
    assert wrong_kind.status_code == 422
    no_initiative = await client.post(url, json={**base, "code": "BRD_01"})
    assert no_initiative.status_code == 422


async def test_two_initiatives_coexist_in_one_test_object(client, initiative):
    url = f"{BASE}/test-objects/{initiative['test_object']['id']}/requirements"
    other = "Z" + uuid.uuid4().hex[:6].upper() + "-2"
    assert (await _create(client, initiative)).status_code == 201
    body = {"kind": "brd", "code": f"{other}_BRD_01", "title": "Other", "importance": "must"}
    assert (await client.post(url, json=body)).status_code == 201
    initiatives = {r["initiative"] for r in (await client.get(url)).json()}
    assert initiatives == {initiative["prefix"], other}


async def test_scope_requirements_come_from_its_test_object(client, initiative):
    created = (await _create(client, initiative)).json()
    listed = await client.get(f"{BASE}/scopes/{initiative['scope']['id']}/requirements")
    assert [r["id"] for r in listed.json()] == [created["id"]]


async def test_scope_without_test_object_has_no_requirements(client, scope):
    resp = await client.get(f"{BASE}/scopes/{scope['id']}/requirements")
    assert resp.status_code == 200
    assert resp.json() == []


async def test_duplicate_code_in_another_case_is_a_conflict(client, initiative):
    assert (await _create(client, initiative)).status_code == 201
    dup = await client.post(
        f"{BASE}/test-objects/{initiative['test_object']['id']}/requirements",
        json={
            "kind": "brd",
            "code": f"{initiative['prefix'].lower()}_brd_01",
            "title": "again",
            "importance": "must",
        },
    )
    assert dup.status_code == 409


async def test_edit_a_manual_requirement(client, initiative):
    created = (await _create(client, initiative)).json()
    resp = await client.patch(
        f"{BASE}/requirements/{created['id']}", json={"title": "New", "importance": "should"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "New"
    assert resp.json()["importance"] == "should"


async def _make_document_origin(requirement_id: str, **fields):
    async with TestSession() as s:
        await s.execute(
            update(TlRequirement)
            .where(TlRequirement.id == uuid.UUID(requirement_id))
            .values(origin=TlRequirementOrigin.DOCUMENT, **fields)
        )
        await s.commit()


async def test_editing_a_document_requirement_text_is_refused(client, initiative):
    created = (await _create(client, initiative)).json()
    await _make_document_origin(created["id"], doc_state=TlRequirementDocState.IN_SYNC)
    resp = await client.patch(f"{BASE}/requirements/{created['id']}", json={"title": "Hacked"})
    assert resp.status_code == 409


async def test_nonstandard_document_code_can_be_assigned(client, initiative):
    created = (await _create(client, initiative, kind="srs")).json()
    await _make_document_origin(
        created["id"], code="REQ-17", doc_ref="REQ-17", doc_state=TlRequirementDocState.IN_SYNC
    )
    url = f"{BASE}/test-objects/{initiative['test_object']['id']}/requirements"
    listed = (await client.get(url)).json()
    assert listed[0]["nonstandard_code"] is True
    new_code = f"{initiative['prefix']}_SRS_07"
    resp = await client.patch(f"{BASE}/requirements/{created['id']}", json={"code": new_code})
    assert resp.status_code == 200, resp.text
    assert resp.json()["code"] == new_code
    assert resp.json()["nonstandard_code"] is False


async def test_link_an_srs_to_a_brd_and_read_both_directions(client, initiative):
    brd = (await _create(client, initiative, "brd", 1)).json()
    srs = (await _create(client, initiative, "srs", 1)).json()
    resp = await client.put(f"{BASE}/requirements/{srs['id']}/links", json={"ids": [brd["id"]]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["brd_ids"] == [brd["id"]]
    listed = {
        r["id"]: r
        for r in (
            await client.get(f"{BASE}/test-objects/{initiative['test_object']['id']}/requirements")
        ).json()
    }
    assert listed[brd["id"]]["srs_ids"] == [srs["id"]]
    cleared = await client.put(f"{BASE}/requirements/{srs['id']}/links", json={"ids": []})
    assert cleared.json()["brd_ids"] == []


async def test_links_must_join_an_srs_to_brds_of_the_same_test_object(client, initiative, scope):
    brd = (await _create(client, initiative, "brd", 1)).json()
    other_brd = (await _create(client, initiative, "brd", 2)).json()
    # a BRD cannot be the source of a link
    resp = await client.put(
        f"{BASE}/requirements/{brd['id']}/links", json={"ids": [other_brd["id"]]}
    )
    assert resp.status_code == 409
    # an SRS cannot point to an SRS
    srs = (await _create(client, initiative, "srs", 1)).json()
    other_srs = (await _create(client, initiative, "srs", 2)).json()
    resp = await client.put(
        f"{BASE}/requirements/{srs['id']}/links", json={"ids": [other_srs["id"]]}
    )
    assert resp.status_code == 409
    # unknown id
    resp = await client.put(
        f"{BASE}/requirements/{srs['id']}/links", json={"ids": [str(uuid.uuid4())]}
    )
    assert resp.status_code == 409


async def test_waive_with_a_reason_and_restore(client, initiative):
    created = (await _create(client, initiative, "srs", 1, req_type="NF")).json()
    resp = await client.put(
        f"{BASE}/requirements/{created['id']}/waive",
        json={"testable": False, "reason": "Not testable with BDD"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["testable"] is False
    assert resp.json()["waiver_reason"] == "Not testable with BDD"
    back = await client.put(f"{BASE}/requirements/{created['id']}/waive", json={"testable": True})
    assert back.json()["testable"] is True
    assert back.json()["waiver_reason"] is None


async def test_acknowledge_clears_the_review_flag_and_the_changed_state(client, initiative):
    created = (await _create(client, initiative)).json()
    await _make_document_origin(
        created["id"], doc_state=TlRequirementDocState.CHANGED, review_needed=True
    )
    resp = await client.post(f"{BASE}/requirements/{created['id']}/acknowledge")
    assert resp.status_code == 200
    assert resp.json()["review_needed"] is False
    assert resp.json()["doc_state"] == "in_sync"


async def test_acknowledge_keeps_missing_in_document(client, initiative):
    created = (await _create(client, initiative)).json()
    await _make_document_origin(created["id"], doc_state=TlRequirementDocState.MISSING_IN_DOCUMENT)
    resp = await client.post(f"{BASE}/requirements/{created['id']}/acknowledge")
    assert resp.json()["doc_state"] == "missing_in_document"


async def test_delete_a_requirement(client, initiative):
    created = (await _create(client, initiative)).json()
    assert (await client.delete(f"{BASE}/requirements/{created['id']}")).status_code == 204
    assert (await client.delete(f"{BASE}/requirements/{created['id']}")).status_code == 404
