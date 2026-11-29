"""Overview cards, detail, radar and CSV of the requirements traceability."""

from __future__ import annotations

import csv
import io
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_lifecycle import TlRequirementSync, TlScope
from app.schemas.test_lifecycle import (
    TlContributingScope,
    TlImportanceCount,
    TlRadarFinding,
    TlTraceCard,
    TlTraceDetail,
    TlTraceExternal,
    TlTraceRequirement,
    TlTraceResult,
    TlTraceScenario,
)
from app.services.test_lifecycle import requirement_sync as sync_svc
from app.services.test_lifecycle import requirements as req_svc
from app.services.test_lifecycle import traceability as trace
from app.services.test_lifecycle.requirements import CODE_RE

_RANK = {"none": 0, "hollow": 1, "planned": 2, "covered": 3}
_IMPORTANCE = ("must", "should", "could", "wont")


class ScopeNotFoundError(Exception):
    pass


def _types(refs: list[trace.ScenarioRef]) -> list[str]:
    return sorted({r.test_type for r in refs if r.test_type and trace._healthy(r)})


async def build_detail(
    db: AsyncSession,
    scope_id: uuid.UUID,
    env: str | None = None,
    *,
    hub_tags: dict[str, uuid.UUID] | None = None,
) -> TlTraceDetail:
    scope = await db.get(TlScope, scope_id)
    if scope is None:
        raise ScopeNotFoundError(str(scope_id))
    prefix = scope.requirement_prefix or ""
    requirements = await req_svc.list_requirements(db, scope_id)
    by_id = {r.id: r for r in requirements}
    refs = await trace.collect_tagged_scenarios(db, scope_id)
    results = await trace.results_by_requirement(db, scope_id, env, refs=refs, hub_tags=hub_tags)
    scenario_result = {
        (code, s.scenario_tag): s for code, res in results.by_code.items() for s in res.scenarios
    }

    # coverage of the SRS first: a BRD derives from them
    state: dict[uuid.UUID, str] = {}
    for req in requirements:
        state[req.id] = trace.coverage_state(refs.get(req.code.lower(), []))

    rows: list[TlTraceRequirement] = []
    for req in requirements:
        code = req.code.lower()
        linked_srs = [by_id[i] for i in req.srs_ids if i in by_id] if req.kind == "brd" else []
        own = refs.get(code, [])
        all_refs = [(r, None) for r in own]
        for srs in linked_srs:
            all_refs += [(r, srs.code) for r in refs.get(srs.code.lower(), [])]
        coverage = state[req.id]
        srs_covered = srs_total = None
        if req.kind == "brd" and linked_srs:
            counted = [s for s in linked_srs if s.testable]
            srs_total = len(counted)
            srs_covered = sum(state[s.id] == "covered" for s in counted)
            if coverage != "covered":
                if srs_total and srs_covered == srs_total:
                    coverage = "covered"
                else:
                    best = max([coverage, *(state[x.id] for x in counted)], key=_RANK.get)
                    coverage = "planned" if best == "covered" else best  # only partly covered
        result = results.by_code.get(code, trace.RequirementResult())
        scenarios = []
        for ref, via in all_refs:
            got = scenario_result.get((code, ref.scenario_tag))
            scenarios.append(
                TlTraceScenario(
                    scenario_id=ref.scenario_id,
                    scenario_tag=ref.scenario_tag,
                    title=ref.title,
                    feature_id=ref.feature_id,
                    feature_code=ref.feature_code,
                    feature_title=ref.feature_title,
                    feature_status=ref.feature_status,
                    test_type=ref.test_type,
                    status_tag=ref.status_tag,
                    flaky=ref.flaky,
                    published=ref.published,
                    result=got.status if got else None,
                    run_id=got.run_id if got else None,
                    run_at=got.run_at if got else None,
                    allure_url=got.allure_url if got else None,
                    via_srs=via,
                    scope_code=ref.scope_code or None,
                )
            )
        rows.append(
            TlTraceRequirement(
                **req.model_dump(),
                coverage=coverage,
                test_types=_types([r for r, _ in all_refs]),
                scenarios=scenarios,
                result=TlTraceResult(
                    state=result.state,
                    satisfaction=result.satisfaction,
                    passed=result.passed,
                    total=result.total,
                    external=[
                        TlTraceExternal(
                            name=e.name,
                            status=e.status or "",
                            run_id=e.run_id,
                            run_at=e.run_at,
                            allure_url=e.allure_url,
                        )
                        for e in result.external
                    ],
                ),
                srs_covered=srs_covered,
                srs_total=srs_total,
                brd_codes=[by_id[i].code for i in req.brd_ids if i in by_id],
                srs_codes=[by_id[i].code for i in req.srs_ids if i in by_id],
            )
        )

    radar = _radar(prefix, rows, refs)
    documents = await sync_svc.list_documents(db, scope_id)
    syncs = await sync_svc.list_syncs(db, scope_id, limit=1)
    open_syncs = (
        await db.execute(
            select(TlRequirementSync.id)
            .where(
                TlRequirementSync.scope_id == scope_id,
                TlRequirementSync.acknowledged_at.is_(None),
            )
            .limit(1)
        )
    ).first()
    card = _card(scope, rows, results.env, len(radar), open_syncs is not None)
    contributors = (
        await db.execute(
            select(TlScope).where(TlScope.requirement_scope_id == scope_id).order_by(TlScope.code)
        )
    ).scalars()
    return TlTraceDetail(
        **card.model_dump(),
        contributing_scopes=[
            TlContributingScope(id=c.id, code=c.code, name=c.name) for c in contributors
        ],
        environments_available=results.envs,
        documents=documents,
        last_sync=syncs[0] if syncs else None,
        requirements=rows,
        radar=radar,
    )


def _card(
    scope: TlScope,
    rows: list[TlTraceRequirement],
    env: str | None,
    radar_count: int,
    unacknowledged: bool,
) -> TlTraceCard:
    brds = [r for r in rows if r.kind == "brd"]
    srs = [r for r in rows if r.kind == "srs"]
    base = [r for r in (brds or srs) if r.testable]  # BRD first: SRS derive from them
    by_importance = {k: TlImportanceCount() for k in _IMPORTANCE}
    types: dict[str, int] = {}
    for r in base:
        item = by_importance[r.importance]
        item.total += 1
        item.covered_green += r.coverage == "covered" and r.result.state == "green"
        if r.coverage == "covered":
            for t in r.test_types:
                types[t] = types.get(t, 0) + 1
    must = by_importance["must"]
    return TlTraceCard(
        scope_id=scope.id,
        code=scope.code,
        name=scope.name,
        prefix=scope.requirement_prefix or "",
        brd_count=len(brds),
        srs_count=len(srs),
        readiness=must.covered_green / must.total if must.total else None,
        by_importance=by_importance,
        test_types=types,
        radar_count=radar_count,
        unacknowledged_sync=unacknowledged,
        env=env,
    )


def _radar(
    prefix: str, rows: list[TlTraceRequirement], refs: dict[str, list[trace.ScenarioRef]]
) -> list[TlRadarFinding]:
    out: list[TlRadarFinding] = []
    known = {r.code.lower() for r in rows}
    for tag in sorted(refs):
        match = CODE_RE.match(tag)
        if tag not in known and match and match.group(1).lower() == prefix.lower():
            names = ", ".join(sorted({r.scenario_tag for r in refs[tag]}))
            out.append(
                TlRadarFinding(
                    kind="orphan_tag",
                    code=tag.upper(),
                    message=f"Il tag {tag.upper()} non corrisponde a nessun requisito ({names})",
                )
            )
    for r in rows:

        def add(kind: str, message: str, code: str = r.code, _id: uuid.UUID = r.id) -> None:
            out.append(TlRadarFinding(kind=kind, code=code, requirement_id=_id, message=message))

        if r.testable and r.coverage == "none" and not r.result.external:
            add("no_tests", f"{r.code} non ha nessun test")
        if r.coverage == "hollow":
            add("hollow", f"{r.code} ha solo scenari saltati, rotti o instabili")
        if r.doc_state == "missing_in_document":
            add("missing_in_document", f"{r.code} non è più nel documento")
        if r.doc_state == "changed":
            add("changed", f"{r.code} è cambiato nel documento")
        if r.review_needed:
            add("review_needed", f"I test di {r.code} vanno rivisti dopo la modifica")
        if r.kind == "srs" and not r.brd_codes:
            add("srs_without_brd", f"{r.code} non è collegato a nessun BRD")
        if r.nonstandard_code:
            add("nonstandard_code", f"{r.code} ha un ID non standard: assegna un codice valido")
    return out


async def build_cards(db: AsyncSession, env: str | None = None) -> list[TlTraceCard]:
    scopes = (
        await db.execute(
            select(TlScope).where(TlScope.requirement_prefix.is_not(None)).order_by(TlScope.code)
        )
    ).scalars()
    fields = set(TlTraceCard.model_fields)
    cards = []
    scopes = list(scopes)
    # every scenario tag of the hub, loaded once for all the initiatives
    hub_tags = (await trace.nrt._all_tag_map(db))[0] if scopes else None
    for scope in scopes:
        detail = await build_detail(db, scope.id, env, hub_tags=hub_tags)
        cards.append(TlTraceCard(**detail.model_dump(include=fields)))
    return cards


def _safe(value: object) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def to_csv(detail: TlTraceDetail) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            "code",
            "kind",
            "title",
            "importance",
            "type",
            "coverage",
            "test_types",
            "scenarios",
            "state",
            "satisfaction",
            "doc_state",
            "waived",
        ]
    )
    for r in detail.requirements:
        writer.writerow(
            [
                _safe(r.code),
                r.kind,
                _safe(r.title),
                r.importance,
                r.req_type or "",
                r.coverage,
                " ".join(r.test_types),
                " ".join(s.scenario_tag for s in r.scenarios),
                r.result.state,
                "" if r.result.satisfaction is None else f"{r.result.satisfaction:.2f}",
                r.doc_state or "",
                "yes" if not r.testable else "",
            ]
        )
    return out.getvalue()
