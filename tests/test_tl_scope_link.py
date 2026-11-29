# ruff: noqa: S101, F811
"""A scope can contribute its scenarios to the traceability of another scope (the initiative)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete

from app.models.test_lifecycle import TlScope
from tests._db import TestSession
from tests.test_tl_features import BASE, _use_test_db, actor, scope  # noqa: F401
from tests.test_tl_traceability_api import _detail, _req, _scenario, initiative  # noqa: F401
from tests.tl_nrt_fixtures import nrt  # noqa: F401


@pytest.fixture
async def e2e_scope(client):
    """A second scope (the e2e tests of the same product), removed at the end."""
    created = (
        await client.post(
            f"{BASE}/scopes",
            json={"code": "E" + uuid.uuid4().hex[:7], "name": "E2E", "repo_folder": "features/e2e"},
        )
    ).json()
    yield created
    async with TestSession() as s:
        await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(created["id"])))
        await s.commit()


async def _link(client, e2e, initiative_scope_id):
    return await client.patch(
        f"{BASE}/scopes/{e2e['id']}", json={"requirement_scope_id": initiative_scope_id}
    )


async def test_a_scope_can_point_to_an_initiative_and_the_link_is_listed(
    client, initiative, e2e_scope
):
    resp = await _link(client, e2e_scope, initiative["scope"]["id"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["requirement_scope_id"] == initiative["scope"]["id"]
    listed = {s["id"]: s for s in (await client.get(f"{BASE}/scopes")).json()}
    assert listed[e2e_scope["id"]]["requirement_scope_id"] == initiative["scope"]["id"]
    cleared = await client.patch(
        f"{BASE}/scopes/{e2e_scope['id']}", json={"requirement_scope_id": None}
    )
    assert cleared.json()["requirement_scope_id"] is None


async def test_the_target_must_be_an_initiative(client, scope, e2e_scope):
    # `scope` has no requirement prefix
    resp = await _link(client, e2e_scope, scope["id"])
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "scope_link_invalid"


async def test_a_scope_cannot_point_to_itself_or_to_another_pointer(client, initiative, e2e_scope):
    assert (await _link(client, e2e_scope, e2e_scope["id"])).status_code == 409
    assert (await _link(client, e2e_scope, initiative["scope"]["id"])).status_code == 200
    third = (
        await client.post(
            f"{BASE}/scopes", json={"code": "T" + uuid.uuid4().hex[:7], "name": "Third"}
        )
    ).json()
    try:
        # e2e_scope itself points to an initiative: it cannot be the target of a chain
        assert (await _link(client, third, e2e_scope["id"])).status_code == 409
    finally:
        async with TestSession() as s:
            await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(third["id"])))
            await s.commit()


async def test_an_initiative_cannot_point_elsewhere_and_a_pointer_cannot_get_a_prefix(
    client, initiative, e2e_scope
):
    other = e2e_scope
    # the initiative has its own prefix: it cannot point to another scope
    assert (await _link(client, initiative["scope"], other["id"])).status_code == 409
    assert (await _link(client, other, initiative["scope"]["id"])).status_code == 200
    resp = await client.patch(
        f"{BASE}/scopes/{other['id']}",
        json={"requirement_prefix": "ZZ" + uuid.uuid4().hex[:4].upper() + "-1"},
    )
    assert resp.status_code == 409


async def test_the_prefix_of_an_initiative_in_use_cannot_be_cleared(client, initiative, e2e_scope):
    assert (await _link(client, e2e_scope, initiative["scope"]["id"])).status_code == 200
    resp = await client.patch(
        f"{BASE}/scopes/{initiative['scope']['id']}", json={"requirement_prefix": None}
    )
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "scope_link_invalid"


async def test_scenarios_of_a_linked_scope_cover_the_requirements_of_the_initiative(
    client, initiative, e2e_scope, actor, nrt
):
    brd = await _req(client, initiative, "brd", 1)
    e2e_init = {"scope": e2e_scope, "prefix": initiative["prefix"]}
    tag = await _scenario(client, e2e_init, actor, brd["code"])
    # not linked yet: the scenario of the other scope is invisible to the initiative
    before = {r["code"]: r for r in (await _detail(client, initiative))["requirements"]}
    assert before[brd["code"]]["coverage"] == "none"
    assert (await _link(client, e2e_scope, initiative["scope"]["id"])).status_code == 200
    await nrt.run("UAT", [(tag, "PASSED")])
    detail = await _detail(client, initiative)
    row = {r["code"]: r for r in detail["requirements"]}[brd["code"]]
    assert row["coverage"] == "covered"
    assert row["test_types"] == ["api"]  # the type of the feature that holds the scenario
    assert row["result"]["state"] == "green"
    assert [s["scope_code"] for s in row["scenarios"]] == [e2e_scope["code"]]
    assert [s["id"] for s in detail["contributing_scopes"]] == [e2e_scope["id"]]
    # unlinking takes the scenario out again
    await client.patch(f"{BASE}/scopes/{e2e_scope['id']}", json={"requirement_scope_id": None})
    after = {r["code"]: r for r in (await _detail(client, initiative))["requirements"]}
    assert after[brd["code"]]["coverage"] == "none"


async def test_requirements_of_a_linked_scope_are_those_of_its_initiative(
    client, initiative, e2e_scope
):
    brd = await _req(client, initiative, "brd", 1)
    await _link(client, e2e_scope, initiative["scope"]["id"])
    listed = (await client.get(f"{BASE}/scopes/{e2e_scope['id']}/requirements")).json()
    assert [r["code"] for r in listed] == [brd["code"]]


async def test_deleting_the_initiative_leaves_the_other_scope_unlinked(
    client, initiative, e2e_scope
):
    await _link(client, e2e_scope, initiative["scope"]["id"])
    async with TestSession() as s:
        await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(initiative["scope"]["id"])))
        await s.commit()
    listed = {s["id"]: s for s in (await client.get(f"{BASE}/scopes")).json()}
    assert listed[e2e_scope["id"]]["requirement_scope_id"] is None
