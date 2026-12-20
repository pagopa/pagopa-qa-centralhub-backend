# ruff: noqa: S101, F811
"""Results of the scenarios behind a requirement: states, satisfaction, environments."""

from __future__ import annotations

import uuid

import pytest
from app.services.test_lifecycle import traceability as trace
from tests._db import TestSession
from sqlalchemy import delete

from app.models.audit_log import AuditLog
from app.models.test_lifecycle import TlScope
from tests.test_tl_features import (  # noqa: F401
    BASE,
    _feature_ids,
    _new_feature,
    _new_scenario,
    _use_test_db,
    actor,
    scope,
)
from tests.test_tl_traceability_coverage import _publish, _tag
from tests.tl_nrt_fixtures import NrtData, nrt  # noqa: F401
from tests.tl_test_object_fixtures import drop_test_object, link_test_object


@pytest.fixture
async def initiative(client, scope, nrt):
    """A scope linked to the test object the NRT fixture writes its runs for."""
    # the scope's root folder names the suite the NRT fixture writes its runs for
    test_object = await link_test_object(client, scope, name=nrt.test_object)
    prefix = "R" + uuid.uuid4().hex[:6].upper() + "-1"
    yield {"scope": scope, "test_object": test_object, "prefix": prefix}
    await drop_test_object(test_object)


@pytest.fixture
async def scope_factory(client):
    """Creates extra scopes with a root folder; removes them with their features' audit."""
    made: list[str] = []

    async def make(repo_folder: str) -> dict:
        resp = await client.post(
            f"{BASE}/scopes",
            json={"area": "Core", "code": "T" + uuid.uuid4().hex[:8], "name": "Altro",
                  "repo_folder": repo_folder},
        )
        assert resp.status_code == 201, resp.text
        made.append(resp.json()["id"])
        return resp.json()

    yield make
    async with TestSession() as s:
        for scope_id in made:
            features = await _feature_ids(s, uuid.UUID(scope_id))
            await s.execute(
                delete(AuditLog).where(
                    AuditLog.resource_type == "tl_feature", AuditLog.resource_id.in_(features)
                )
            )
            await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(scope_id)))
        await s.commit()


async def _requirement(client, init, kind="brd", n=1):
    code = f"{init['prefix']}_{kind.upper()}_{n:02d}"
    resp = await client.post(
        f"{BASE}/test-objects/{init['test_object']['id']}/requirements",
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
        return await trace.results_by_requirement(s, uuid.UUID(init["test_object"]["id"]), env)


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
    set_env = await client.patch(
        f"{BASE}/test-objects/{initiative['test_object']['id']}", json={"reference_env": "UAT"}
    )
    assert set_env.status_code == 200
    assert (await _results(initiative)).env == "UAT"
    await client.patch(
        f"{BASE}/test-objects/{initiative['test_object']['id']}", json={"reference_env": "ALL"}
    )
    assert (await _results(initiative)).env == "PROD"  # ALL = automatic


async def test_a_scenario_skipped_in_the_latest_run_has_no_result(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    tag = await _scenario(client, initiative, actor, req["code"])
    await nrt.run("UAT", [(tag, "PASSED")])
    await nrt.run("UAT", [(tag, "SKIPPED")])
    res = (await _results(initiative)).by_code[req["code"].lower()]
    assert res.state == "grey"  # the older pass is never used
    assert res.satisfaction is None
    assert (res.passed, res.total) == (0, 1)


async def test_only_latest_run_counts(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    both = await _scenario(client, initiative, actor, req["code"])
    only_old = await _scenario(client, initiative, actor, req["code"])
    await nrt.run("UAT", [(both, "PASSED"), (only_old, "PASSED")])
    await nrt.run("UAT", [(both, "PASSED")])  # the newer run does not include `only_old`
    res = (await _results(initiative)).by_code[req["code"].lower()]
    assert (res.passed, res.total, res.with_result) == (1, 2, 1)
    assert res.state == "amber"
    assert res.satisfaction == 0.5


async def test_latest_run_is_per_test_type_and_env(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    api = await _scenario(client, initiative, actor, req["code"])
    e2e = await _scenario(client, initiative, actor, req["code"])
    await nrt.run("UAT", [(api, "PASSED")], test_type="API")
    await nrt.run("UAT", [(e2e, "PASSED")], test_type="E2E")  # does not hide the API run
    await nrt.run("DEV", [(api, "FAILED"), (e2e, "FAILED")], test_type="API")  # nor another env
    results = await _results(initiative, "UAT")
    res = results.by_code[req["code"].lower()]
    assert (res.passed, res.total) == (2, 2)
    assert sorted(results.envs) == ["DEV", "UAT"]


async def test_latest_run_spans_suite_versions(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    tag = await _scenario(client, initiative, actor, req["code"])
    await nrt.run("UAT", [(tag, "PASSED")], version="1")
    await nrt.run("UAT", [(tag, "FAILED")], version="2")
    res = (await _results(initiative)).by_code[req["code"].lower()]
    assert res.state == "red"


async def test_external_tagged_results_use_the_latest_run_only(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    await nrt.run("UAT", [(req["code"], "PASSED")], scenario_name="Outside A")
    await nrt.run("UAT", [(None, "PASSED")], scenario_name="Unrelated")
    res = (await _results(initiative)).by_code[req["code"].lower()]
    assert res.external == []  # the run that carried the tag is not the latest any more


async def test_by_env_has_one_map_per_environment(client, initiative, actor, nrt):
    req = await _requirement(client, initiative)
    tag = await _scenario(client, initiative, actor, req["code"])
    await nrt.run("PROD", [(tag, "PASSED")])
    await nrt.run("UAT", [(tag, "FAILED")])
    results = await _results(initiative)
    assert set(results.by_env) == {"PROD", "UAT"}
    code = req["code"].lower()
    assert results.by_env["PROD"][code].state == "green"
    assert results.by_env["UAT"][code].state == "red"
    assert results.by_code is results.by_env["PROD"]


async def test_a_test_object_without_runs_has_no_results(client, initiative, actor):
    req = await _requirement(client, initiative)
    await _scenario(client, initiative, actor, req["code"])
    results = await _results(initiative)
    assert results.envs == [] and results.by_env == {}
    assert results.by_code[req["code"].lower()].state == "grey"


async def test_results_come_from_the_suites_of_every_linked_scope(
    client, initiative, actor, nrt, scope_factory
):
    """FDR3 and FDR3 - e2e: two scopes, two suites in the results, one traceability object."""
    req = await _requirement(client, initiative)
    integration = await _scenario(client, initiative, actor, req["code"])
    e2e = NrtData()
    try:
        e2e_scope = await scope_factory(f"src/e2e/{e2e.test_object}/features")
        e2e_init = {**initiative, "scope": e2e_scope}
        e2e_scenario = await _scenario(client, e2e_init, actor, req["code"])
        await nrt.run("UAT", [(integration, "PASSED")], test_type="INTEGRATION")
        await e2e.run("UAT", [(e2e_scenario, "FAILED")], test_type="E2E")
        # the e2e scope is not linked yet: its scenario does not count
        res = (await _results(initiative)).by_code[req["code"].lower()]
        assert (res.passed, res.with_result, res.total) == (1, 1, 1)
        linked = await client.patch(
            f"{BASE}/scopes/{e2e_scope['id']}",
            json={"test_object": initiative["test_object"]["name"]},
        )
        assert linked.status_code == 200, linked.text
        res = (await _results(initiative)).by_code[req["code"].lower()]
        assert (res.passed, res.with_result, res.total) == (1, 2, 2)
        assert res.state == "amber"  # the e2e failure now counts
        # without a root folder the scope has no suite: its results no longer count
        await client.patch(f"{BASE}/scopes/{initiative['scope']['id']}", json={"repo_folder": None})
        res = (await _results(initiative)).by_code[req["code"].lower()]
        assert (res.passed, res.with_result, res.total) == (0, 1, 2)
    finally:
        await e2e.cleanup()


def test_resolve_env_rules():
    assert trace.resolve_env({"DEV", "UAT"}, "ALL", None) == "UAT"
    assert trace.resolve_env({"DEV", "UAT"}, "UAT", "ALL") == "UAT"
    assert trace.resolve_env({"DEV", "UAT"}, None, None) == "UAT"
    assert trace.resolve_env({"DEV", "PROD"}, None, None) == "PROD"
    assert trace.resolve_env({"DEV"}, "PROD", None) == "PROD"
    assert trace.resolve_env({"PROD"}, "UAT", "DEV") == "DEV"
    assert trace.resolve_env(set(), None, None) is None
