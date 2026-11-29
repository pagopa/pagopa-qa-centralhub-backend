# ruff: noqa: S101, F811
"""Results of the scenarios behind a requirement: states, satisfaction, environments."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import update

from app.models.test_lifecycle import TlScope
from app.services.test_lifecycle import traceability as trace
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
    prefix = "R" + uuid.uuid4().hex[:6].upper() + "-1"
    resp = await client.patch(f"{BASE}/scopes/{scope['id']}", json={"requirement_prefix": prefix})
    assert resp.status_code == 200, resp.text
    return {"scope": scope, "prefix": prefix}


async def _requirement(client, init, kind="brd", n=1):
    code = f"{init['prefix']}_{kind.upper()}_{n:02d}"
    resp = await client.post(
        f"{BASE}/scopes/{init['scope']['id']}/requirements",
        json={"kind": kind, "code": code, "title": code, "importance": "must"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _scenario(client, init, actor, code, *, tags=("runnable",), implemented=True):
    """A scenario of an implemented feature carrying `code`; returns the bare identity tag."""
    feat = await _new_feature(client, init["scope"], actor, test_type="api")
    scenario = await _new_scenario(client, feat, actor)
    await _tag(scenario, [*tags, code])
    if implemented:
        await _publish(feat)
    return scenario["tag"].lstrip("@")


async def _results(init, env=None):
    async with TestSession() as s:
        return await trace.results_by_requirement(s, uuid.UUID(init["scope"]["id"]), env)


async def test_latest_run_decides_not_the_history(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    tag = await _scenario(client, initiative, actor, req["code"])
    await nrt.run("UAT", [(tag, "FAILED")])
    await nrt.run("UAT", [(tag, "PASSED")])
    res = (await _results(initiative)).by_code[req["code"].lower()]
    assert res.state == "green"
    assert res.satisfaction == 1.0
    assert (res.passed, res.total) == (1, 1)


async def test_a_scenario_never_run_lowers_the_figure(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    tag = await _scenario(client, initiative, actor, req["code"])
    await _scenario(client, initiative, actor, req["code"])  # never executed
    await nrt.run("UAT", [(tag, "PASSED")])
    res = (await _results(initiative)).by_code[req["code"].lower()]
    assert res.state == "amber"
    assert res.satisfaction == 0.5


async def test_failures_make_it_red_and_broken_wins_over_passes(client, initiative, actor, nrt):
    failing = await _requirement(client, initiative, n=1)
    mixed = await _requirement(client, initiative, n=2)
    a = await _scenario(client, initiative, actor, failing["code"])
    b = await _scenario(client, initiative, actor, mixed["code"])
    c = await _scenario(client, initiative, actor, mixed["code"])
    await nrt.run("UAT", [(a, "FAILED"), (b, "PASSED"), (c, "BROKEN")])
    by_code = (await _results(initiative)).by_code
    assert by_code[failing["code"].lower()].state == "red"
    assert by_code[mixed["code"].lower()].state == "red"
    assert by_code[mixed["code"].lower()].satisfaction == 0.5


async def test_no_executions_is_grey_with_no_figure(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    await _scenario(client, initiative, actor, req["code"])
    res = (await _results(initiative)).by_code[req["code"].lower()]
    assert res.state == "grey"
    assert res.satisfaction is None


async def test_skipped_and_unpublished_scenarios_are_not_in_the_pool(
    client, initiative, actor, nrt
):
    req = await _requirement(client, initiative)
    ok = await _scenario(client, initiative, actor, req["code"])
    skipped = await _scenario(client, initiative, actor, req["code"], tags=("skip",))
    draft = await _scenario(client, initiative, actor, req["code"], implemented=False)
    await nrt.run("UAT", [(ok, "PASSED"), (skipped, "FAILED"), (draft, "FAILED")])
    res = (await _results(initiative)).by_code[req["code"].lower()]
    assert (res.passed, res.total) == (1, 1)
    assert res.state == "green"
    assert res.external == []  # executions of hub scenarios are never "external"


async def test_a_test_outside_the_hub_counts_as_external(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    hub = await _scenario(client, initiative, actor, req["code"])
    await nrt.run(
        "UAT", [(hub, "PASSED"), (req["code"], "FAILED")], scenario_name="Outside scenario"
    )
    res = (await _results(initiative)).by_code[req["code"].lower()]
    assert len(res.external) == 1
    assert res.external[0].status == "FAILED"
    assert (res.passed, res.total) == (1, 2)
    assert res.state == "amber"


async def test_requirement_tag_in_another_case_still_matches_external_results(
    client, initiative, actor, nrt
):
    req = await _requirement(client, initiative)
    await nrt.run("UAT", [(req["code"].lower(), "PASSED")], scenario_name="Lower case tag")
    res = (await _results(initiative)).by_code[req["code"].lower()]
    assert len(res.external) == 1
    assert res.state == "green"


async def test_a_brd_pools_the_scenarios_of_its_srs(client, initiative, actor, nrt):
    brd = await _requirement(client, initiative, "brd", 1)
    srs = await _requirement(client, initiative, "srs", 1)
    linked = await client.put(f"{BASE}/requirements/{srs['id']}/links", json={"ids": [brd["id"]]})
    assert linked.status_code == 200
    tag = await _scenario(client, initiative, actor, srs["code"])
    await nrt.run("UAT", [(tag, "PASSED")])
    by_code = (await _results(initiative)).by_code
    assert by_code[srs["code"].lower()].state == "green"
    assert by_code[brd["code"].lower()].state == "green"
    assert by_code[brd["code"].lower()].total == 1


async def test_environment_selection_and_default(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    tag = await _scenario(client, initiative, actor, req["code"])
    await nrt.run("PROD", [(tag, "PASSED")])
    await nrt.run("UAT", [(tag, "FAILED")])
    default = await _results(initiative)
    assert default.env == "PROD"  # highest of PROD, UAT, DEV with results
    assert sorted(default.envs) == ["PROD", "UAT"]
    assert default.by_code[req["code"].lower()].state == "green"
    uat = await _results(initiative, "UAT")
    assert uat.env == "UAT"
    assert uat.by_code[req["code"].lower()].state == "red"
    async with TestSession() as s:
        await s.execute(
            update(TlScope)
            .where(TlScope.id == uuid.UUID(initiative["scope"]["id"]))
            .values(reference_env="UAT")
        )
        await s.commit()
    assert (await _results(initiative)).env == "UAT"


async def test_a_skipped_only_latest_run_is_ignored(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    tag = await _scenario(client, initiative, actor, req["code"])
    await nrt.run("UAT", [(tag, "PASSED")])
    await nrt.run("UAT", [(tag, "SKIPPED")])
    assert (await _results(initiative)).by_code[req["code"].lower()].state == "green"


def test_resolve_env_rules():
    assert trace.resolve_env({"DEV", "UAT"}, None, None) == "UAT"
    assert trace.resolve_env({"DEV", "PROD"}, None, None) == "PROD"
    assert trace.resolve_env({"DEV"}, "PROD", None) == "PROD"
    assert trace.resolve_env({"PROD"}, "UAT", "DEV") == "DEV"
    assert trace.resolve_env(set(), None, None) is None
