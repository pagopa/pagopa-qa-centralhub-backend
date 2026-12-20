"""Requirements traceability computed at read time.

The scenario to requirement link is only the tag in `tl_scenario_contents.extra_tags`; nothing is
stored. Coverage looks at what is published (Git side) and at what is only planned (working
revision); results come from the NRT executions.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_lifecycle import (
    TlFeature,
    TlFeatureRevision,
    TlFeatureStatus,
    TlRequirement,
    TlRequirementKind,
    TlScenario,
    TlScenarioContent,
    TlScope,
    TlTestObject,
)
from app.models.test_metrics import TestRun, TestSuite
from app.services.test_lifecycle import nrt, result_suites
from app.services.test_lifecycle.requirements import CODE_RE, _link_maps

# Same precedence as the hub (`tags.py`): a file that carries two status tags is skipped/broken
# before it is runnable, so it must never count as healthy coverage.
STATUS_TAGS = ("skip", "broken", "runnable")
_IMPLEMENTED = (TlFeatureStatus.IMPLEMENTED, TlFeatureStatus.RUNNING)


@dataclass
class ScenarioRef:
    scenario_id: uuid.UUID
    scenario_tag: str
    title: str
    feature_id: uuid.UUID
    feature_code: str
    feature_title: str
    feature_status: str
    test_type: str | None
    status_tag: str  # runnable | skip | broken | none
    flaky: bool
    published: bool  # the tag is in the published (merged) revision
    scope_code: str = ""  # the scope holding the scenario (a test object can have several)

    @property
    def implemented(self) -> bool:
        return self.feature_status in {s.value for s in _IMPLEMENTED}


def _status_tag(tags: list[str]) -> str:
    lowered = {t.lower() for t in tags}
    return next((s for s in STATUS_TAGS if s in lowered), "none")


async def collect_tagged_scenarios(
    db: AsyncSession, test_object_id: uuid.UUID
) -> dict[str, list[ScenarioRef]]:
    """Scenarios of the scopes linked to the test object carrying a requirement-shaped tag, by
    lower-case tag.

    Decided per scenario: a tag found in the published revision is `published`; a tag found only
    in the working revision is not. Tags that match no requirement are returned too (the radar
    uses them to find typos).
    """
    scope_ids = list(
        (
            await db.execute(select(TlScope.id).where(TlScope.test_object_id == test_object_id))
        ).scalars()
    )
    if not scope_ids:
        return {}
    features = list(
        (await db.execute(select(TlFeature).where(TlFeature.scope_id.in_(scope_ids)))).scalars()
    )
    if not features:
        return {}
    scope_codes = dict(
        (await db.execute(select(TlScope.id, TlScope.code).where(TlScope.id.in_(scope_ids)))).all()
    )
    revision_ids = {
        rid
        for f in features
        for rid in (f.published_revision_id, f.working_revision_id)
        if rid is not None
    }
    if not revision_ids:
        return {}
    titles = dict(
        (
            await db.execute(
                select(TlFeatureRevision.id, TlFeatureRevision.title).where(
                    TlFeatureRevision.id.in_(revision_ids)
                )
            )
        ).all()
    )
    rows = (
        await db.execute(
            select(TlScenarioContent, TlScenario.tag)
            .join(TlScenario, TlScenario.id == TlScenarioContent.scenario_id)
            .where(TlScenarioContent.revision_id.in_(revision_ids))
        )
    ).all()
    contents: dict[tuple[uuid.UUID, uuid.UUID], tuple[TlScenarioContent, str]] = {
        (c.revision_id, c.scenario_id): (c, tag) for c, tag in rows
    }
    by_revision: dict[uuid.UUID, list[uuid.UUID]] = {}
    for revision_id, scenario_id in contents:
        by_revision.setdefault(revision_id, []).append(scenario_id)

    out: dict[str, list[ScenarioRef]] = {}
    for feature in features:
        seen: dict[tuple[uuid.UUID, str], ScenarioRef] = {}
        for revision_id, published in (
            (feature.published_revision_id, True),
            (feature.working_revision_id, False),
        ):
            if revision_id is None:
                continue
            for scenario_id in by_revision.get(revision_id, []):
                content, scenario_tag = contents[(revision_id, scenario_id)]
                for raw in content.extra_tags or []:
                    if not CODE_RE.match(raw):
                        continue
                    key = (scenario_id, raw.lower())
                    if key in seen:
                        continue  # already found in the published revision
                    seen[key] = ScenarioRef(
                        scenario_id=scenario_id,
                        scenario_tag=scenario_tag,
                        title=content.title,
                        feature_id=feature.id,
                        feature_code=feature.code,
                        feature_title=titles.get(revision_id, ""),
                        feature_status=feature.status.value,
                        test_type=feature.test_type,
                        status_tag=_status_tag(content.extra_tags or []),
                        flaky="flaky" in {t.lower() for t in content.extra_tags or []},
                        published=published,
                        scope_code=scope_codes.get(feature.scope_id, ""),
                    )
        for (_, code), ref in seen.items():
            out.setdefault(code, []).append(ref)
    for refs in out.values():
        refs.sort(key=lambda r: (r.feature_code, r.scenario_tag))
    return out


def _healthy(ref: ScenarioRef) -> bool:
    return ref.published and ref.implemented and ref.status_tag == "runnable"


def coverage_state(refs: list[ScenarioRef]) -> str:
    """`none` | `planned` | `hollow` | `covered` for the scenarios carrying one requirement."""
    if not refs:
        return "none"
    if any(_healthy(r) for r in refs):
        return "covered"
    if all(r.published and r.implemented for r in refs):
        return "hollow"
    return "planned"


# ── Results ───────────────────────────────────────────────────────────────────

ENV_ORDER = ("PROD", "UAT", "DEV")


def resolve_env(
    available: Iterable[str], reference_env: str | None, explicit: str | None = None
) -> str | None:
    """The environment to show: the one asked for, else the test object's, else the best with
    results. `ALL` is not an environment: it means "no single one", i.e. the automatic choice."""
    for candidate in (explicit, reference_env):
        if candidate and candidate != "ALL":
            return candidate
    have = set(available)
    return next((e for e in ENV_ORDER if e in have), None)


@dataclass
class ScenarioResult:
    scenario_tag: str | None  # identity tag of a hub scenario; None for an external test
    name: str | None
    status: str | None  # PASSED | FAILED | BROKEN | None (not run)
    run_id: uuid.UUID | None = None
    run_at: datetime | None = None
    allure_url: str | None = None
    origin: str | None = None


@dataclass
class RequirementResult:
    state: str = "grey"  # green | amber | red | grey
    satisfaction: float | None = None
    passed: int = 0
    total: int = 0
    with_result: int = 0
    scenarios: list[ScenarioResult] = field(default_factory=list)
    external: list[ScenarioResult] = field(default_factory=list)


@dataclass
class TraceResults:
    env: str | None  # the environment `by_code` refers to
    envs: list[str]  # environments of the latest runs
    by_code: dict[str, RequirementResult]
    by_env: dict[str, dict[str, RequirementResult]] = field(default_factory=dict)


async def latest_run_ids(
    db: AsyncSession, test_object_names: list[str]
) -> dict[tuple[str, str, str], uuid.UUID]:
    """The latest run of each (test object name, test type, environment), across suite versions.

    `test_object_names`: the suites of the traceability object's scopes (`result_suites`), each
    with its own latest runs. Only these runs feed the results: a scenario that is not in them has
    no result, whatever it did in an older run.
    """
    names = sorted({n.lower() for n in test_object_names if n})
    if not names:
        return {}
    suite_name = func.lower(TestSuite.test_object)
    rows = (
        await db.execute(
            select(suite_name, TestSuite.test_type, TestRun.env, TestRun.id)
            .join(TestRun, TestRun.suite_id == TestSuite.id)
            .where(suite_name.in_(names))
            .where(TestRun.env.is_not(None))
            .distinct(suite_name, TestSuite.test_type, TestRun.env)
            .order_by(
                suite_name,
                TestSuite.test_type,
                TestRun.env,
                TestRun.timestamp_start.desc().nulls_last(),
                TestRun.id,
            )
        )
    ).all()
    return {
        (name, test_type, nrt._value(env)): run_id for name, test_type, env, run_id in rows
    }


async def suites_of_test_object(db: AsyncSession, test_object_id: uuid.UUID) -> list[str]:
    """The suites the results come from: those of the scopes linked to the test object."""
    stmt = select(TlScope.repo_folder).where(TlScope.test_object_id == test_object_id)
    folders = (await db.execute(stmt)).scalars()
    return sorted({s for s in await result_suites.suites_of(folders) if s})


def _state(passed: int, total: int, with_result: int, failed: int, broken: int) -> str:
    if total == 0 or with_result == 0:
        return "grey"
    if passed == total:
        return "green"
    if broken or passed == 0:
        return "red"
    return "amber"


def _sorted_envs(envs: set[str]) -> list[str]:
    return sorted(envs, key=lambda e: (ENV_ORDER.index(e) if e in ENV_ORDER else 99, e))


async def results_by_requirement(
    db: AsyncSession,
    test_object_id: uuid.UUID,
    env: str | None = None,
    *,
    refs: dict[str, list[ScenarioRef]] | None = None,
    hub_tags: dict[str, uuid.UUID] | None = None,
) -> TraceResults:
    """Result per requirement (by lower-case code), for every environment of the latest runs.

    Pool of a requirement: its healthy scenarios (published, implemented, runnable), plus those of
    its SRS for a BRD. A scenario without a result in the latest run counts in the total, so it
    lowers the figure. Tests that carry only the requirement tag (outside the hub) are added as
    external results. `by_code` refers to the chosen environment (`env`, else the test object's
    reference, else the best with results); `by_env` has one map per environment.
    `refs` and `hub_tags` can be passed in when the caller already has them (cards of many objects).
    """
    test_object = await db.get(TlTestObject, test_object_id)
    requirements = list(
        (
            await db.execute(
                select(TlRequirement).where(TlRequirement.test_object_id == test_object_id)
            )
        ).scalars()
    )
    if test_object is None or not requirements:
        reference = test_object.reference_env if test_object else None
        return TraceResults(env=resolve_env((), reference, env), envs=[], by_code={})
    by_srs, _ = await _link_maps(db, test_object_id)
    if refs is None:
        refs = await collect_tagged_scenarios(db, test_object_id)

    def own_codes(req: TlRequirement) -> list[str]:
        codes = [req.code.lower()]
        if req.kind == TlRequirementKind.BRD:
            for srs in (r for r in requirements if req.id in by_srs.get(r.id, [])):
                codes.append(srs.code.lower())
        return codes

    pools: dict[str, list[ScenarioRef]] = {}
    for req in requirements:
        seen: dict[uuid.UUID, ScenarioRef] = {}
        for code in own_codes(req):
            for ref in refs.get(code, []):
                if _healthy(ref):
                    seen.setdefault(ref.scenario_id, ref)
        pools[req.code.lower()] = list(seen.values())

    latest_runs = await latest_run_ids(db, await suites_of_test_object(db, test_object.id))
    envs = {run_env for (_, _, run_env) in latest_runs}
    scenario_ids = list({ref.scenario_id for pool in pools.values() for ref in pool})
    scenario_tags = await nrt._tag_map(db, scenario_ids)
    code_variants = {v for r in requirements for v in (r.code, r.code.lower(), r.code.upper())}
    rows = (
        await nrt._executions(
            db,
            list(scenario_tags) + sorted(code_variants),
            run_ids=list(latest_runs.values()),
        )
        if latest_runs
        else []
    )
    runs_by = nrt._group(rows, scenario_tags)
    if hub_tags is None:
        hub_tags, _ = await nrt._all_tag_map(db)
    chosen = resolve_env(envs, test_object.reference_env, env)

    external_by_code: dict[str, list[Any]] = {}
    for row in rows:
        row_tags = row.tags or []
        if any(t in hub_tags for t in row_tags):
            continue
        for t in {t.lower() for t in row_tags}:
            external_by_code.setdefault(t, []).append(row)

    def build(target_env: str | None) -> dict[str, RequirementResult]:
        def latest(sid: uuid.UUID) -> Any | None:
            return next(
                (
                    r
                    for r in runs_by.get(sid, [])
                    if r.env == target_env and r.status in nrt.COUNTED
                ),
                None,
            )

        out: dict[str, RequirementResult] = {}
        for req in requirements:
            code = req.code.lower()
            result = RequirementResult()
            failed = broken = 0
            for ref in pools[code]:
                run = latest(ref.scenario_id)
                result.total += 1
                if run is None:
                    result.scenarios.append(ScenarioResult(ref.scenario_tag, ref.title, None))
                    continue
                result.with_result += 1
                result.passed += run.status == "PASSED"
                failed += run.status == "FAILED"
                broken += run.status == "BROKEN"
                result.scenarios.append(
                    ScenarioResult(
                        ref.scenario_tag,
                        ref.title,
                        run.status,
                        run.run_id,
                        run.run_at,
                        run.allure_url,
                        run.origin,
                    )
                )
            names: set[str] = set()
            for ext_code in own_codes(req):
                for row in external_by_code.get(ext_code, []):
                    status = nrt._value(row.status)
                    if nrt._value(row.env) != target_env or status not in nrt.COUNTED:
                        continue
                    key = row.scenario_name or str(row.id)
                    if key in names:
                        continue  # rows come newest first: the first is the latest
                    names.add(key)
                    result.external.append(
                        ScenarioResult(
                            None,
                            row.scenario_name,
                            status,
                            row.run_id,
                            row.timestamp_start,
                            row.allure_url or row.run_allure_url,
                            row.test_origin,
                        )
                    )
                    result.total += 1
                    result.with_result += 1
                    result.passed += status == "PASSED"
                    failed += status == "FAILED"
                    broken += status == "BROKEN"
            result.state = _state(result.passed, result.total, result.with_result, failed, broken)
            result.satisfaction = (
                result.passed / result.total if result.total and result.with_result else None
            )
            out[code] = result
        return out

    by_env = {e: build(e) for e in _sorted_envs(envs)}
    by_code = by_env[chosen] if chosen in by_env else build(chosen)
    return TraceResults(env=chosen, envs=_sorted_envs(envs), by_code=by_code, by_env=by_env)
