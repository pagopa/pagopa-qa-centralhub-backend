# ruff: noqa: S101, F811
"""Which scenarios carry a requirement tag, and what that means for coverage."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete, select, update

from app.models.test_lifecycle import (
    TlFeature,
    TlFeatureRevision,
    TlFeatureStatus,
    TlPolarity,
    TlRevisionStatus,
    TlScenarioContent,
    TlScenarioKind,
    TlScope,
)
from app.services.test_lifecycle import traceability as trace
from tests._db import TestSession
from tests.tl_test_object_fixtures import drop_test_object, link_test_object
from tests.test_tl_features import (  # noqa: F401
    BASE,
    _new_feature,
    _new_scenario,
    _use_test_db,
    actor,
    scope,
)

CODE = "PFM-1_BRD_03"


async def _tag(scenario: dict, tags: list[str]) -> None:
    async with TestSession() as s:
        await s.execute(
            update(TlScenarioContent)
            .where(TlScenarioContent.scenario_id == uuid.UUID(scenario["id"]))
            .values(extra_tags=tags)
        )
        await s.commit()


async def _publish(feat: dict, status=TlFeatureStatus.IMPLEMENTED) -> None:
    """The working revision becomes the published one (a merged feature)."""
    async with TestSession() as s:
        row = await s.get(TlFeature, uuid.UUID(feat["id"]))
        row.published_revision_id = row.working_revision_id
        row.working_revision_id = None
        row.status = status
        await s.commit()


async def _reopen(feat: dict, scenario: dict, tags: list[str]) -> None:
    """A new working revision whose scenario carries `tags`, on top of the published one."""
    async with TestSession() as s:
        feature = await s.get(TlFeature, uuid.UUID(feat["id"]))
        published = await s.get(TlFeatureRevision, feature.published_revision_id)
        working = TlFeatureRevision(
            feature_id=feature.id,
            number=published.number + 1,
            status=TlRevisionStatus.DRAFT,
            title=published.title,
            created_by="t@example.test",
        )
        s.add(working)
        await s.flush()
        content = (
            await s.execute(
                select(TlScenarioContent).where(
                    TlScenarioContent.revision_id == published.id,
                    TlScenarioContent.scenario_id == uuid.UUID(scenario["id"]),
                )
            )
        ).scalar_one()
        s.add(
            TlScenarioContent(
                revision_id=working.id,
                scenario_id=content.scenario_id,
                position=content.position,
                title=content.title,
                kind=TlScenarioKind.SCENARIO,
                polarity=TlPolarity.POSITIVO,
                extra_tags=tags,
                steps=content.steps,
            )
        )
        feature.working_revision_id = working.id
        await s.commit()


@pytest.fixture(autouse=True)
async def _linked_scope(_use_test_db, client, scope):
    """Every scope of these tests belongs to a test object (traceability is by test object)."""
    test_object = await link_test_object(client, scope)
    yield
    await drop_test_object(test_object)


async def _collect(scope_id: str):
    async with TestSession() as s:
        test_object_id = (await s.get(TlScope, uuid.UUID(scope_id))).test_object_id
        return await trace.collect_tagged_scenarios(s, test_object_id)


async def _setup(client, scope, actor, tags, *, status=TlFeatureStatus.IMPLEMENTED, publish=True):
    feat = await _new_feature(client, scope, actor, test_type="api")
    scenario = await _new_scenario(client, feat, actor)
    await _tag(scenario, tags)
    if publish:
        await _publish(feat, status)
    return feat, scenario


async def test_published_runnable_scenario_in_an_implemented_feature_is_covered(
    client, scope, actor
):
    feat, scenario = await _setup(client, scope, actor, ["runnable", CODE])
    refs = (await _collect(scope["id"]))[CODE.lower()]
    assert len(refs) == 1
    ref = refs[0]
    assert ref.scenario_tag == scenario["tag"]
    assert ref.feature_code == feat["code"]
    assert ref.test_type == "api"
    assert ref.status_tag == "runnable"
    assert ref.published is True
    assert trace.coverage_state(refs) == "covered"


async def test_a_tag_only_in_the_working_revision_is_planned_never_covered(client, scope, actor):
    feat, scenario = await _setup(client, scope, actor, ["runnable"])
    await _reopen(feat, scenario, ["runnable", CODE])
    refs = (await _collect(scope["id"]))[CODE.lower()]
    assert [r.published for r in refs] == [False]
    assert trace.coverage_state(refs) == "planned"


async def test_a_published_tag_removed_in_the_working_revision_stays_covered(client, scope, actor):
    feat, scenario = await _setup(client, scope, actor, ["runnable", CODE])
    await _reopen(feat, scenario, ["runnable"])
    refs = (await _collect(scope["id"]))[CODE.lower()]
    assert trace.coverage_state(refs) == "covered"  # Git still has it until the change merges


async def test_a_feature_not_yet_implemented_is_planned(client, scope, actor):
    _, _ = await _setup(client, scope, actor, ["runnable", CODE], status=TlFeatureStatus.DESIGNED)
    assert trace.coverage_state((await _collect(scope["id"]))[CODE.lower()]) == "planned"


async def test_draft_feature_is_planned(client, scope, actor):
    await _setup(client, scope, actor, ["runnable", CODE], publish=False)
    refs = (await _collect(scope["id"]))[CODE.lower()]
    assert [r.published for r in refs] == [False]
    assert trace.coverage_state(refs) == "planned"


async def test_skipped_and_broken_scenarios_are_hollow(client, scope, actor):
    await _setup(client, scope, actor, ["skip", CODE])
    assert trace.coverage_state((await _collect(scope["id"]))[CODE.lower()]) == "hollow"
    other = "PFM-1_BRD_04"
    await _setup(client, scope, actor, ["broken", other])
    assert trace.coverage_state((await _collect(scope["id"]))[other.lower()]) == "hollow"


async def test_flaky_alone_is_hollow_but_flaky_on_runnable_is_covered(client, scope, actor):
    await _setup(client, scope, actor, ["flaky", CODE])
    assert trace.coverage_state((await _collect(scope["id"]))[CODE.lower()]) == "hollow"
    other = "PFM-1_BRD_05"
    await _setup(client, scope, actor, ["runnable", "flaky", other])
    assert trace.coverage_state((await _collect(scope["id"]))[other.lower()]) == "covered"


async def test_one_runnable_scenario_among_skipped_ones_is_covered(client, scope, actor):
    await _setup(client, scope, actor, ["skip", CODE])
    await _setup(client, scope, actor, ["runnable", CODE])
    assert trace.coverage_state((await _collect(scope["id"]))[CODE.lower()]) == "covered"


async def test_a_hollow_and_a_planned_scenario_make_it_planned(client, scope, actor):
    await _setup(client, scope, actor, ["skip", CODE])
    await _setup(client, scope, actor, ["runnable", CODE], publish=False)
    assert trace.coverage_state((await _collect(scope["id"]))[CODE.lower()]) == "planned"


async def test_tag_matching_ignores_case(client, scope, actor):
    await _setup(client, scope, actor, ["runnable", "pfm-1_brd_03"])
    refs = (await _collect(scope["id"]))[CODE.lower()]
    assert trace.coverage_state(refs) == "covered"


async def test_scenarios_without_requirement_tags_and_other_scopes_are_ignored(
    client, scope, actor
):
    await _setup(client, scope, actor, ["runnable", "custom", "ui"])
    other = (
        await client.post(
            f"{BASE}/scopes", json={
                "area": "Core", "code": "O" + uuid.uuid4().hex[:7], "name": "Other"}
        )
    ).json()
    try:
        feat = await _new_feature(client, other, actor)
        sc = await _new_scenario(client, feat, actor)
        await _tag(sc, ["runnable", CODE])
        other_object = await link_test_object(client, other)
        try:
            assert await _collect(scope["id"]) == {}
            assert CODE.lower() in await _collect(other["id"])
        finally:
            await drop_test_object(other_object)
    finally:
        async with TestSession() as s:
            await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(other["id"])))
            await s.commit()


def test_no_scenarios_means_no_coverage():
    assert trace.coverage_state([]) == "none"


async def test_a_scenario_with_two_status_tags_follows_the_hub_precedence(client, scope, actor):
    # skip > broken > runnable: a file merged on Git with both @runnable and @skip is skipped
    await _setup(client, scope, actor, ["runnable", "skip", CODE])
    refs = (await _collect(scope["id"]))[CODE.lower()]
    assert refs[0].status_tag == "skip"
    assert trace.coverage_state(refs) == "hollow"
    other = "PFM-1_BRD_06"
    await _setup(client, scope, actor, ["runnable", "broken", other])
    assert trace.coverage_state((await _collect(scope["id"]))[other.lower()]) == "hollow"


async def test_scopes_sharing_a_test_object_pool_their_scenarios(client, scope, actor):
    name = (await client.get(f"{BASE}/scopes")).json()
    own = next(x for x in name if x["id"] == scope["id"])["test_object"]
    second = (
        await client.post(
            f"{BASE}/scopes",
            json={
                "area": "Core",
                "code": "P" + uuid.uuid4().hex[:7], "name": "Second", "test_object": own},
        )
    ).json()
    try:
        await _setup(client, scope, actor, ["runnable", CODE])
        feat = await _new_feature(client, second, actor, test_type="e2e")
        sc = await _new_scenario(client, feat, actor)
        await _tag(sc, ["runnable", CODE])
        await _publish(feat)
        refs = (await _collect(scope["id"]))[CODE.lower()]
        assert len(refs) == 2
        assert {r.scope_code for r in refs} == {scope["code"], second["code"]}
    finally:
        async with TestSession() as s:
            await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(second["id"])))
            await s.commit()
