# ruff: noqa: S101, F811
"""Traceability overview, detail, radar and CSV through the API."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete

from app.models.test_lifecycle import TlRequirementSync, TlScope
from tests._db import TestSession
from tests.test_tl_features import (  # noqa: F401
    BASE,
    _new_feature,
    _new_scenario,
    _use_test_db,
    actor,
    scope,
)
from tests.test_tl_traceability_coverage import _publish, _tag
from tests.tl_nrt_fixtures import nrt  # noqa: F401


@pytest.fixture
async def initiative(client, scope):
    prefix = "A" + uuid.uuid4().hex[:6].upper() + "-1"
    resp = await client.patch(f"{BASE}/scopes/{scope['id']}", json={"requirement_prefix": prefix})
    assert resp.status_code == 200, resp.text
    return {"scope": scope, "prefix": prefix}


async def _req(client, init, kind, n, importance="must", **extra):
    code = f"{init['prefix']}_{kind.upper()}_{n:02d}"
    resp = await client.post(
        f"{BASE}/scopes/{init['scope']['id']}/requirements",
        json={"kind": kind, "code": code, "title": f"T {code}", "importance": importance, **extra},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _scenario(client, init, actor, code, *, tags=("runnable",), implemented=True):
    feat = await _new_feature(client, init["scope"], actor, test_type="api")
    scenario = await _new_scenario(client, feat, actor)
    await _tag(scenario, [*tags, code])
    if implemented:
        await _publish(feat)
    return scenario["tag"].lstrip("@")


async def _detail(client, init, **params):
    resp = await client.get(f"{BASE}/traceability/{init['scope']['id']}", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_a_covered_green_srs_makes_its_brd_covered_and_the_card_ready(
    client, initiative, actor, nrt
):
    brd = await _req(client, initiative, "brd", 1)
    srs = await _req(client, initiative, "srs", 1, req_type="F")
    await client.put(f"{BASE}/requirements/{srs['id']}/links", json={"ids": [brd["id"]]})
    tag = await _scenario(client, initiative, actor, srs["code"])
    await nrt.run("UAT", [(tag, "PASSED")])
    detail = await _detail(client, initiative)
    rows = {r["code"]: r for r in detail["requirements"]}
    assert rows[srs["code"]]["coverage"] == "covered"
    assert rows[brd["code"]]["coverage"] == "covered"
    assert (rows[brd["code"]]["srs_covered"], rows[brd["code"]]["srs_total"]) == (1, 1)
    assert rows[brd["code"]]["test_types"] == ["api"]
    assert rows[brd["code"]]["result"]["state"] == "green"
    assert rows[brd["code"]]["srs_codes"] == [srs["code"]]
    assert detail["readiness"] == 1.0  # only the BRD counts, the SRS derive from it
    assert detail["by_importance"]["must"] == {"total": 1, "covered_green": 1}
    assert detail["test_types"] == {"api": 1}
    assert detail["env"] == "UAT" and detail["environments_available"] == ["UAT"]
    scenarios = rows[brd["code"]]["scenarios"]
    assert [(s["via_srs"], s["result"]) for s in scenarios] == [(srs["code"], "PASSED")]


async def test_partly_covered_brd_is_not_covered(client, initiative, actor, nrt):
    brd = await _req(client, initiative, "brd", 1)
    covered = await _req(client, initiative, "srs", 1)
    open_srs = await _req(client, initiative, "srs", 2)
    for srs in (covered, open_srs):
        await client.put(f"{BASE}/requirements/{srs['id']}/links", json={"ids": [brd["id"]]})
    await _scenario(client, initiative, actor, covered["code"])
    rows = {r["code"]: r for r in (await _detail(client, initiative))["requirements"]}
    assert rows[brd["code"]]["coverage"] == "planned"
    assert (rows[brd["code"]]["srs_covered"], rows[brd["code"]]["srs_total"]) == (1, 2)


async def test_waived_requirements_are_left_out_of_the_readiness(client, initiative, actor, nrt):
    done = await _req(client, initiative, "brd", 1)
    waived = await _req(client, initiative, "brd", 2)
    tag = await _scenario(client, initiative, actor, done["code"])
    await nrt.run("UAT", [(tag, "PASSED")])
    await client.put(
        f"{BASE}/requirements/{waived['id']}/waive", json={"testable": False, "reason": "NF"}
    )
    detail = await _detail(client, initiative)
    assert detail["readiness"] == 1.0
    assert detail["by_importance"]["must"]["total"] == 1


async def test_readiness_is_none_without_must_requirements(client, initiative):
    await _req(client, initiative, "brd", 1, importance="could")
    detail = await _detail(client, initiative)
    assert detail["readiness"] is None
    assert detail["by_importance"]["could"]["total"] == 1


async def test_radar_finds_typos_gaps_and_inconsistencies(client, initiative, actor):
    brd = await _req(client, initiative, "brd", 1)
    await _req(client, initiative, "srs", 1)  # no BRD, no tests
    skipped = await _req(client, initiative, "brd", 2)
    await _scenario(client, initiative, actor, skipped["code"], tags=("skip",))
    typo = f"{initiative['prefix']}_BRD_99"
    await _scenario(client, initiative, actor, typo)
    kinds = {(f["kind"], f["code"]) for f in (await _detail(client, initiative))["radar"]}
    assert ("no_tests", brd["code"]) in kinds
    assert ("srs_without_brd", f"{initiative['prefix']}_SRS_01") in kinds
    assert ("hollow", skipped["code"]) in kinds
    assert ("orphan_tag", typo) in kinds


async def test_overview_lists_initiatives_with_a_prefix_only(client, initiative, scope):
    await _req(client, initiative, "brd", 1)
    other = (
        await client.post(f"{BASE}/scopes", json={"code": "Z" + uuid.uuid4().hex[:7], "name": "No"})
    ).json()
    try:
        cards = (await client.get(f"{BASE}/traceability")).json()
        mine = [c for c in cards if c["scope_id"] == initiative["scope"]["id"]]
        assert len(mine) == 1
        assert mine[0]["prefix"] == initiative["prefix"]
        assert mine[0]["brd_count"] == 1 and mine[0]["srs_count"] == 0
        assert all(c["scope_id"] != other["id"] for c in cards)
    finally:
        async with TestSession() as s:
            await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(other["id"])))
            await s.commit()


async def test_csv_has_a_header_and_a_line_per_requirement_and_neutralises_formulas(
    client, initiative
):
    await _req(client, initiative, "brd", 1)
    risky = await _req(client, initiative, "brd", 2)
    await client.patch(f"{BASE}/requirements/{risky['id']}", json={"title": "=HYPERLINK(1)"})
    resp = await client.get(f"{BASE}/traceability/{initiative['scope']['id']}/csv")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    lines = resp.text.strip().splitlines()
    assert lines[0].startswith("code,kind,title,importance")
    assert len(lines) == 3
    assert "'=HYPERLINK(1)" in resp.text


async def test_unknown_scope_and_bad_env(client, initiative):
    assert (await client.get(f"{BASE}/traceability/{uuid.uuid4()}")).status_code == 404
    bad = await client.get(f"{BASE}/traceability/{initiative['scope']['id']}", params={"env": "X"})
    assert bad.status_code == 422


async def test_card_flags_an_unacknowledged_sync(client, initiative):
    await _req(client, initiative, "brd", 1)
    assert (await _detail(client, initiative))["unacknowledged_sync"] is False
    async with TestSession() as s:
        s.add(
            TlRequirementSync(
                scope_id=uuid.UUID(initiative["scope"]["id"]),
                actor="a@example.test",
                diff={"added": ["X"], "changed": [], "removed": []},
            )
        )
        await s.commit()
    detail = await _detail(client, initiative)
    assert detail["unacknowledged_sync"] is True
    assert detail["last_sync"]["diff"]["added"] == ["X"]


async def test_the_cards_load_the_scenario_tag_map_once_not_once_per_initiative(
    client, initiative, monkeypatch
):
    from app.services.test_lifecycle import nrt

    await _req(client, initiative, "brd", 1)
    second = (
        await client.post(
            f"{BASE}/scopes", json={"code": "Q" + uuid.uuid4().hex[:7], "name": "Two"}
        )
    ).json()
    try:
        prefix = "C" + uuid.uuid4().hex[:6].upper() + "-3"
        await client.patch(f"{BASE}/scopes/{second['id']}", json={"requirement_prefix": prefix})
        made = await client.post(
            f"{BASE}/scopes/{second['id']}/requirements",
            json={"kind": "brd", "code": f"{prefix}_BRD_01", "title": "t", "importance": "must"},
        )
        assert made.status_code == 201, made.text
        calls = []
        real = nrt._all_tag_map

        async def spy(db):
            calls.append(1)
            return await real(db)

        monkeypatch.setattr(nrt, "_all_tag_map", spy)
        resp = await client.get(f"{BASE}/traceability")
        assert resp.status_code == 200
        assert (
            sum(c["scope_id"] in (initiative["scope"]["id"], second["id"]) for c in resp.json())
            == 2
        )
        assert len(calls) == 1
    finally:
        async with TestSession() as s:
            await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(second["id"])))
            await s.commit()
