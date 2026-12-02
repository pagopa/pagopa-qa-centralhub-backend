from __future__ import annotations

import uuid
from typing import Any
from sqlalchemy import exists, func, or_, select, cast, VARCHAR
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_lifecycle import (
    TlFeature,
    TlFeatureRevision,
    TlFeatureStatus,
    TlIssue,
    TlIssueStatus,
    TlRevisionStatus,
    TlScenario,
    TlScenarioAlias,
    TlScenarioContent,
    TlScenarioKind,
    TlScope,
)
from app.models.user import User
from app.schemas.test_lifecycle import (
    TlFeatureCreate,
    TlFeatureDetail,
    TlFeatureListItem,
    TlFeatureUpdate,
    TlFreeNumbers,
    TlLineError,
    TlRevisionOut,
    TlRevisionUpdate,
    TlScenarioCreate,
    TlScenarioOut,
    TlScenarioUpdate,
)
from app.services.test_lifecycle import history, jira_tasks
from app.services.test_lifecycle.actors import UnknownActorError, resolve_actor
from app.services.test_lifecycle.alias_guard import number_held_by_aliases
from app.services.test_lifecycle.deletable import undeletable_clause
from app.services.test_lifecycle.display_status import (
    display_status,
    is_running,
    working_statuses,
)
from app.services.test_lifecycle.gherkin import (
    feature_code,
    scenario_tag,
    validate_steps,
)
from app.services.test_lifecycle.repo_path import PathInUseError, PathLockedError, path_in_use
from app.services.test_lifecycle.scopes import ScopeNotFoundError
from app.services.test_lifecycle.tags import DEFAULT_STATUS, default_test_type


class FeatureNotFoundError(Exception):
    pass


class RevisionNotFoundError(Exception):
    pass


class ScenarioNotFoundError(Exception):
    pass


class UnknownUserError(Exception):
    """Un id utente (owner/reviewer/owner implementazione) non esiste o non è attivo."""


class InvalidAssignmentError(Exception):
    """Assegnazione di persone incoerente (es. reviewer uguale all'owner di progettazione)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class StaleLockError(Exception):
    pass


class NumberNotFreeError(Exception):
    """The number chosen for a new feature or scenario is neither a free gap nor the next one."""

    def __init__(self, number: int) -> None:
        super().__init__(f"number {number} not free")
        self.number = number


class RevisionLockedError(Exception):
    def __init__(self, status: TlRevisionStatus):
        super().__init__(status.value)
        self.status = status


# ── helpers ───────────────────────────────────────────────────────────────────

async def _ensure_users(db: AsyncSession, ids: list[uuid.UUID | None]) -> None:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return
    found = set(
        (
            await db.execute(
                select(User.id).where(User.id.in_(wanted), User.is_active.is_(True))
            )
        ).scalars()
    )
    if wanted - found:
        raise UnknownUserError(", ".join(str(i) for i in wanted - found))


async def _lock_feature(db: AsyncSession, feature_id: uuid.UUID) -> TlFeature:
    feature = (
        await db.execute(
            select(TlFeature)
            .where(TlFeature.id == feature_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if feature is None:
        raise FeatureNotFoundError(str(feature_id))
    return feature


async def _lock_revision(
    db: AsyncSession, feature_id: uuid.UUID, revision_id: uuid.UUID
) -> TlFeatureRevision:
    rev = (
        await db.execute(
            select(TlFeatureRevision)
            .where(TlFeatureRevision.id == revision_id, TlFeatureRevision.feature_id == feature_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if rev is None:
        raise RevisionNotFoundError(str(revision_id))
    return rev


def _require_draft(rev: TlFeatureRevision) -> None:
    if rev.status != TlRevisionStatus.DRAFT:
        raise RevisionLockedError(rev.status)


def _require_lock(rev: TlFeatureRevision, lock_version: int) -> None:
    if rev.lock_version != lock_version:
        raise StaleLockError(f"{rev.lock_version} != {lock_version}")


def _scenario_out(
    scenario: TlScenario, content: TlScenarioContent
) -> TlScenarioOut:
    errors = validate_steps(content.steps, kind=content.kind, examples=content.examples)
    return TlScenarioOut(
        id=scenario.id,
        number=scenario.number,
        tag=scenario.tag,
        position=content.position,
        title=content.title,
        kind=content.kind,
        polarity=content.polarity,
        extra_tags=list(content.extra_tags or []),
        steps=content.steps,
        examples=content.examples,
        detail_link=content.detail_link,
        errors=[TlLineError(line=e.line, message=e.message) for e in errors],
    )


async def _revision_out(db: AsyncSession, rev: TlFeatureRevision) -> TlRevisionOut:
    rows = (
        await db.execute(
            select(TlScenario, TlScenarioContent)
            .join(TlScenarioContent, TlScenarioContent.scenario_id == TlScenario.id)
            .where(TlScenarioContent.revision_id == rev.id)
            .order_by(TlScenarioContent.position)
        )
    ).all()
    background_errors: list[TlLineError] = []
    if rev.background_steps and rev.background_steps.strip():
        background_errors = [
            TlLineError(line=e.line, message=e.message)
            for e in validate_steps(
                rev.background_steps, kind=TlScenarioKind.SCENARIO, examples=None, background=True
            )
        ]
    return TlRevisionOut(
        id=rev.id,
        number=rev.number,
        status=rev.status,
        lock_version=rev.lock_version,
        title=rev.title,
        description=rev.description,
        background_steps=rev.background_steps,
        requirements_url=rev.requirements_url,
        product_issue_key=rev.product_issue_key,
        reverse_engineering=rev.reverse_engineering,
        design_estimate_days=rev.design_estimate_days,
        impl_estimate_days=rev.impl_estimate_days,
        created_by=rev.created_by,
        approved_by=rev.approved_by,
        approved_at=rev.approved_at,
        origin=rev.origin,
        pr_number=rev.pr_number,
        pr_url=rev.pr_url,
        pr_state=rev.pr_state,
        pr_error=rev.pr_error,
        work_branch=rev.work_branch,
        base_stale=rev.base_stale,
        merged_commit_sha=rev.merged_commit_sha,
        created_at=rev.created_at,
        updated_at=rev.updated_at,
        scenarios=[_scenario_out(s, c) for s, c in rows],
        background_errors=background_errors,
    )


async def _compact_positions(db: AsyncSession, revision_id: uuid.UUID) -> None:
    contents = list(
        (
            await db.execute(
                select(TlScenarioContent)
                .where(TlScenarioContent.revision_id == revision_id)
                .order_by(TlScenarioContent.position)
            )
        ).scalars()
    )
    for i, c in enumerate(contents, start=1):
        if c.position != i:
            c.position = i


# ── feature ───────────────────────────────────────────────────────────────────

async def create_feature(db: AsyncSession, data: TlFeatureCreate) -> uuid.UUID:
    epic_entries = await scope_epic_entries(db, data.scope_id)
    feature, _rev, _scope, _actor = await insert_feature(db, data, epic_entries)
    await db.commit()
    return feature.id


async def scope_epic_entries(db: AsyncSession, scope_id: uuid.UUID) -> dict[str, Any]:
    """Jira state of the scope's QA Epic, read before any transaction (for the detail)."""
    scope_epic = (
        await db.execute(select(TlScope.jira_qa_epic_key).where(TlScope.id == scope_id))
    ).scalar_one_or_none()
    await db.rollback()
    if not scope_epic:
        return {}
    try:
        return await jira_tasks.verify_keys({"epic": scope_epic}, epics={"epic"})
    except (jira_tasks.JiraIssueNotFound, jira_tasks.JiraNotAnEpic):
        return {}  # l'ambito resta con la sua Epic: la feature nasce comunque


async def insert_feature(
    db: AsyncSession, data: TlFeatureCreate, epic_entries: dict[str, Any]
) -> tuple[TlFeature, TlFeatureRevision, TlScope, User]:
    """Feature + draft revision 1 with `tl.feature.created`, flushed and not committed."""
    actor = await resolve_actor(db, data.actor_email)
    await _ensure_users(db, [data.design_owner_id])
    scope = (
        await db.execute(
            select(TlScope)
            .where(TlScope.id == data.scope_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if scope is None:
        raise ScopeNotFoundError(str(data.scope_id))
    number = await _pick_feature_number(db, scope, data.number)
    scope.next_feature_number = max(scope.next_feature_number, number + 1)
    feature = TlFeature(
        scope_id=scope.id,
        number=number,
        code=feature_code(scope.code, number),
        status=TlFeatureStatus.DRAFT,
        design_owner_id=data.design_owner_id,
        test_type=data.test_type or default_test_type(scope.repo_folder),
        created_by=actor.email,
        jira_cache=epic_entries,
    )
    db.add(feature)
    await db.flush()
    revision = TlFeatureRevision(
        feature_id=feature.id,
        number=1,
        status=TlRevisionStatus.DRAFT,
        title=data.title,
        created_by=actor.email,
    )
    db.add(revision)
    await db.flush()
    feature.working_revision_id = revision.id
    history.record_event(
        db, feature.id, "tl.feature.created", actor,
        {"code": feature.code, "title": data.title},
    )
    return feature, revision, scope, actor


# ── free numbers ──────────────────────────────────────────────────────────────
# A feature deleted before reaching Git, or a scenario removed from the only draft it lived in,
# leaves a gap. The person creating the next one chooses whether to fill a gap or go on in
# sequence; a number that ever reached Git, history or the NRT results is never free.


async def _feature_number_taken(db: AsyncSession, scope: TlScope, number: int) -> bool:
    used_here = (
        await db.execute(
            select(TlFeature.id)
            .where(TlFeature.scope_id == scope.id, TlFeature.number == number)
            .limit(1)
        )
    ).first()
    if used_here is not None:
        return True
    # a code can be taken by a feature that kept it when it was moved here from another scope
    code_taken = (
        await db.execute(
            select(TlFeature.id).where(TlFeature.code == feature_code(scope.code, number)).limit(1)
        )
    ).first()
    return code_taken is not None or await number_held_by_aliases(db, scope.code, number)


async def _next_feature_number(db: AsyncSession, scope: TlScope) -> int:
    number = scope.next_feature_number
    while await _feature_number_taken(db, scope, number):
        number += 1
    return number


async def _free_feature_gaps(db: AsyncSession, scope: TlScope) -> list[int]:
    candidates = range(1, scope.next_feature_number)
    if not candidates:
        return []
    used_here = set(
        (await db.execute(select(TlFeature.number).where(TlFeature.scope_id == scope.id))).scalars()
    )
    codes = {feature_code(scope.code, n): n for n in candidates if n not in used_here}
    if not codes:
        return []
    taken_codes = set(
        (await db.execute(select(TlFeature.code).where(TlFeature.code.in_(list(codes))))).scalars()
    )
    prefix = f"{scope.code.upper()}_"
    aliases = [
        a.upper()
        for a in (
            await db.execute(
                select(TlScenarioAlias.alias).where(
                    func.upper(TlScenarioAlias.alias).startswith(prefix, autoescape=True)
                )
            )
        ).scalars()
    ]
    free = []
    for code, n in codes.items():
        if code in taken_codes:
            continue
        held = f"{prefix}{n:03d}_"
        if any(a.startswith(held) for a in aliases):
            continue
        free.append(n)
    return sorted(free)


async def free_feature_numbers(db: AsyncSession, scope_id: uuid.UUID) -> TlFreeNumbers:
    scope = await db.get(TlScope, scope_id)
    if scope is None:
        raise ScopeNotFoundError(str(scope_id))
    return TlFreeNumbers(
        free=await _free_feature_gaps(db, scope), next=await _next_feature_number(db, scope)
    )


async def _pick_feature_number(db: AsyncSession, scope: TlScope, wanted: int | None) -> int:
    """The number of a new feature of `scope` (locked): the next one, or a free one chosen."""
    following = await _next_feature_number(db, scope)
    if wanted is None or wanted == following:
        return following
    if wanted < scope.next_feature_number and not await _feature_number_taken(db, scope, wanted):
        return wanted
    raise NumberNotFreeError(wanted)


async def _free_scenario_gaps(
    db: AsyncSession, feature: TlFeature, scope_code: str
) -> tuple[list[int], dict[int, TlScenario]]:
    """Free scenario numbers of `feature` and the unused identities holding some of them.

    An identity with no content in any revision and no alias is unused (it lived only in a
    draft); a number below `next_scenario_number` with no identity at all is free too, unless
    an alias already uses its tag.
    """
    identities = list(
        (await db.execute(select(TlScenario).where(TlScenario.feature_id == feature.id))).scalars()
    )
    in_use = set(
        (
            await db.execute(
                select(TlScenario.id).where(
                    TlScenario.feature_id == feature.id,
                    or_(
                        exists().where(TlScenarioContent.scenario_id == TlScenario.id),
                        exists().where(TlScenarioAlias.scenario_id == TlScenario.id),
                    ),
                )
            )
        ).scalars()
    )
    unused = {s.number: s for s in identities if s.id not in in_use}
    numbered = {s.number for s in identities}
    prefix = f"{scope_code.upper()}_{feature.number:03d}_"
    aliases = {
        a.upper().lstrip("@")
        for a in (
            await db.execute(
                select(TlScenarioAlias.alias).where(
                    func.upper(TlScenarioAlias.alias).startswith(prefix, autoescape=True)
                )
            )
        ).scalars()
    }
    free = set(unused)
    for n in range(1, feature.next_scenario_number):
        tag = scenario_tag(scope_code, feature.number, n).lstrip("@")
        if n not in numbered and tag not in aliases:
            free.add(n)
    return sorted(free), unused


async def free_scenario_numbers(db: AsyncSession, feature_id: uuid.UUID) -> TlFreeNumbers:
    feature = await db.get(TlFeature, feature_id)
    if feature is None:
        raise FeatureNotFoundError(str(feature_id))
    scope_code = (
        await db.execute(select(TlScope.code).where(TlScope.id == feature.scope_id))
    ).scalar_one()
    free, _ = await _free_scenario_gaps(db, feature, scope_code)
    return TlFreeNumbers(free=free, next=feature.next_scenario_number)


JIRA_KEY_FIELDS = ("jira_design_key", "jira_impl_key", "jira_qa_epic_key")


async def current_revision(db: AsyncSession, feature: TlFeature) -> TlFeatureRevision | None:
    """The revision whose Jira keys the feature columns mirror: working, else published."""
    rev_id = feature.working_revision_id or feature.published_revision_id
    return await db.get(TlFeatureRevision, rev_id) if rev_id else None


def sync_current_keys(feature: TlFeature, revision: TlFeatureRevision | None) -> None:
    """Copy the revision's Jira keys onto the feature (the feature mirrors the current revision)."""
    if revision is None:
        return
    for field in JIRA_KEY_FIELDS:
        setattr(feature, field, getattr(revision, field))


async def set_current_keys(db: AsyncSession, feature: TlFeature, **keys: str | None) -> None:
    """Write Jira keys on the current revision and on the feature mirror, together."""
    if not keys:
        return
    revision = await current_revision(db, feature)
    for field, value in keys.items():
        assert field in JIRA_KEY_FIELDS  # noqa: S101 - programming error, not user input
        if revision is not None:
            setattr(revision, field, value)
        setattr(feature, field, value)
    if revision is not None:
        # `updated_at` is server-generated: reload now so later sync reads never lazy-load
        await db.flush()
        await db.refresh(revision)


# Campi che sono guardie del submit: modificabili solo con la revisione di lavoro in bozza.
_DRAFT_ONLY_FIELDS = ("design_owner_id", "jira_design_key", "test_type", "target_path")
# Il reviewer può essere riassegnato anche durante la review (R17).
_REVIEWER_STATUSES = (TlRevisionStatus.DRAFT, TlRevisionStatus.IN_REVIEW)


async def update_feature(
    db: AsyncSession, feature_id: uuid.UUID, data: TlFeatureUpdate
) -> TlFeatureDetail:
    changes = data.model_dump(exclude_unset=True, exclude={"actor_email"})
    # verifica su Jira prima di aprire la transazione (nessuna rete con lock tenuti)
    jira_entries = await jira_tasks.verify_keys(
        {k: changes.get(k) for k in ("jira_design_key", "jira_impl_key", "jira_qa_epic_key")},
        epics={"jira_qa_epic_key"},
    )
    actor = await resolve_actor(db, data.actor_email)
    feature = await _lock_feature(db, feature_id)
    # Solo i cambi effettivi contano per i vincoli di stato (un PATCH idempotente non è bloccato).
    changes = {k: v for k, v in changes.items() if getattr(feature, k) != v}
    working_status: TlRevisionStatus | None = None
    if feature.working_revision_id is not None:
        working_status = (
            await db.execute(
                select(TlFeatureRevision.status)
                .where(TlFeatureRevision.id == feature.working_revision_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
    if any(k in changes for k in _DRAFT_ONLY_FIELDS) and working_status != TlRevisionStatus.DRAFT:
        raise RevisionLockedError(working_status or TlRevisionStatus.APPROVED)
    if "target_path" in changes:
        if feature.git_path is not None:
            raise PathLockedError(feature.code)
        if changes["target_path"] is not None:
            other = await path_in_use(db, changes["target_path"], feature.id)
            if other is not None:
                raise PathInUseError(other)
    if "reviewer_id" in changes:
        if working_status not in _REVIEWER_STATUSES:
            raise RevisionLockedError(working_status or TlRevisionStatus.APPROVED)
        if changes["reviewer_id"] is None and working_status == TlRevisionStatus.IN_REVIEW:
            raise InvalidAssignmentError(
                "reviewer_required",
                "Durante la review il reviewer non può essere rimosso, solo sostituito",
            )
    await _ensure_users(
        db, [changes.get(k) for k in ("design_owner_id", "reviewer_id", "impl_owner_id")]
    )
    if "reviewer_id" in changes or "design_owner_id" in changes:
        owner = changes.get("design_owner_id", feature.design_owner_id)
        reviewer = changes.get("reviewer_id", feature.reviewer_id)
        if owner is not None and owner == reviewer:
            raise InvalidAssignmentError(
                "reviewer_is_owner",
                "Il reviewer non può coincidere con l'owner di progettazione",
            )
    new_design = changes.get("jira_design_key")
    if new_design and feature.working_revision_id is not None:
        if await jira_tasks.design_key_reused(
            db, feature.id, feature.working_revision_id, new_design
        ):
            raise InvalidAssignmentError(
                "jira_design_key_reused", jira_tasks.DESIGN_KEY_REUSED_REASON
            )
    for key, value in changes.items():
        if key not in JIRA_KEY_FIELDS:
            setattr(feature, key, value)
    await set_current_keys(db, feature, **{k: v for k, v in changes.items() if k in JIRA_KEY_FIELDS})
    jira_tasks.merge_cache(feature, jira_entries)
    if changes:
        history.record_event(
            db, feature.id, "tl.feature.updated", actor,
            {k: (str(v) if v is not None else None) for k, v in changes.items()},
        )
    await db.commit()
    return await get_feature_detail(db, feature_id)


async def get_feature_detail(
    db: AsyncSession, feature_id: uuid.UUID, actor_email: str | None = None
) -> TlFeatureDetail:
    # import locale: workflow importa features (helper di lock/serializzazione)
    from app.services.test_lifecycle import workflow
    from app.services.test_lifecycle.git_publish import revision_file_path

    row = (
        await db.execute(
            select(TlFeature, TlScope)
            .join(TlScope, TlScope.id == TlFeature.scope_id)
            .where(TlFeature.id == feature_id)
        )
    ).first()
    if row is None:
        raise FeatureNotFoundError(str(feature_id))
    feature, scope = row
    scope_code = scope.code
    open_issues = (
        await db.execute(
            select(func.count())
            .select_from(TlIssue)
            .where(TlIssue.feature_id == feature_id, TlIssue.status == TlIssueStatus.OPEN)
        )
    ).scalar_one()
    working = published = None
    working_rev = published_rev = None
    if feature.working_revision_id:
        working_rev = await db.get(TlFeatureRevision, feature.working_revision_id)
        working = await _revision_out(db, working_rev) if working_rev else None
    if feature.published_revision_id:
        published_rev = await db.get(TlFeatureRevision, feature.published_revision_id)
        published = await _revision_out(db, published_rev) if published_rev else None
    actor: User | None = None
    if actor_email:
        try:
            actor = await resolve_actor(db, actor_email)
        except UnknownActorError:
            actor = None
    current = working or published
    product_key = current.product_issue_key if current else None
    design_reused = bool(
        working_rev is not None
        and feature.jira_design_key
        and await jira_tasks.design_key_reused(
            db, feature.id, working_rev.id, feature.jira_design_key
        )
    )
    file_rev = working_rev or published_rev
    return TlFeatureDetail(
        id=feature.id,
        code=feature.code,
        number=feature.number,
        status=feature.status,
        display_status=display_status(
            feature.status, working_rev.status if working_rev is not None else None
        ),
        is_running=is_running(feature.status),
        scope_id=feature.scope_id,
        scope_code=scope_code,
        scope_name=scope.name,
        design_owner_id=feature.design_owner_id,
        reviewer_id=feature.reviewer_id,
        impl_owner_id=feature.impl_owner_id,
        test_type=feature.test_type,
        jira_design_key=feature.jira_design_key,
        jira_impl_key=feature.jira_impl_key,
        created_by=feature.created_by,
        created_at=feature.created_at,
        updated_at=feature.updated_at,
        working_revision=working,
        published_revision=published,
        transitions=workflow.available_transitions(
            feature, working_rev, actor, working, scope, design_reused
        ),
        git_path=feature.git_path,
        target_path=feature.target_path,
        file_path=revision_file_path(scope, feature, file_rev) if file_rev is not None else None,
        open_issues=open_issues,
        jira=jira_tasks.jira_links(feature, scope, product_key),
        jira_history=jira_tasks.jira_history(
            feature, scope, await jira_tasks.revisions_of(db, feature.id)
        ),
        jira_error=feature.jira_error,
        jira_qa_epic_key=feature.jira_qa_epic_key,
        jira_qa_epic_effective=jira_tasks.effective_epic(feature, scope),
        migration_note=feature.migration_note,
        migrated_from=feature.migrated_from,
        alignment_pending=feature.alignment_pending,
        import_source=feature.import_source,
    )


async def list_features(
    db: AsyncSession,
    scope_id: uuid.UUID | None = None,
    status: TlFeatureStatus | None = None,
    owner_id: uuid.UUID | None = None,
    tags: str | None = None,
) -> list[TlFeatureListItem]:
    stmt = (
        select(TlFeature, TlScope.code, undeletable_clause())
        .join(TlScope, TlScope.id == TlFeature.scope_id)
        .order_by(func.lower(TlScope.code), TlFeature.number)
    )
    if scope_id is not None:
        stmt = stmt.where(TlFeature.scope_id == scope_id)
    if owner_id is not None:
        stmt = stmt.where(
            or_(
                TlFeature.design_owner_id == owner_id,
                TlFeature.impl_owner_id == owner_id,
                TlFeature.reviewer_id == owner_id,
            )
        )

    if tags is not None:
        requested_tags = tags.split(',')
        stmt = stmt.join(TlScenario, TlScenario.feature_id == TlFeature.id, isouter=True)\
                 .join(TlScenarioContent, TlScenarioContent.scenario_id == TlScenario.id, isouter=True)\
                 .where(*(
                    cast(TlScenarioContent.extra_tags, VARCHAR).contains(tag.strip(), autoescape=True)
                    for tag in requested_tags
                 )).group_by(TlFeature.id, TlScope.code, undeletable_clause())

    rows = (await db.execute(stmt)).all()
    working = await working_statuses(db, [f for f, _, _ in rows])
    if status is not None:
        # `running` is the badge; every other status is the one shown
        rows = [
            r for r in rows
            if (is_running(r[0].status) if status == TlFeatureStatus.RUNNING
                else display_status(r[0].status, working.get(r[0].id)) == status)
        ]
    scope_names = dict((await db.execute(select(TlScope.id, TlScope.name))).all())
    shown = {
        f.id: f.working_revision_id or f.published_revision_id
        for f, _, _ in rows
        if f.working_revision_id or f.published_revision_id
    }
    rev_ids = list(set(shown.values()))
    titles: dict[uuid.UUID, str] = {}
    counts: dict[uuid.UUID, int] = {}
    if rev_ids:
        titles = dict(
            (
                await db.execute(
                    select(TlFeatureRevision.id, TlFeatureRevision.title).where(
                        TlFeatureRevision.id.in_(rev_ids)
                    )
                )
            ).all()
        )
        counts = dict(
            (
                await db.execute(
                    select(TlScenarioContent.revision_id, func.count())
                    .where(TlScenarioContent.revision_id.in_(rev_ids))
                    .group_by(TlScenarioContent.revision_id)
                )
            ).all()
        )
    out: list[TlFeatureListItem] = []
    for f, scope_code, blocked in rows:
        rev_id = shown.get(f.id)
        out.append(
            TlFeatureListItem(
                id=f.id,
                code=f.code,
                number=f.number,
                title=titles.get(rev_id) if rev_id else None,
                status=f.status,
                display_status=display_status(f.status, working.get(f.id)),
                is_running=is_running(f.status),
                scope_id=f.scope_id,
                scope_code=scope_code,
                scope_name=scope_names.get(f.scope_id),
                design_owner_id=f.design_owner_id,
                reviewer_id=f.reviewer_id,
                impl_owner_id=f.impl_owner_id,
                test_type=f.test_type,
                scenario_count=counts.get(rev_id, 0) if rev_id else 0,
                updated_at=f.updated_at,
                deletable=not blocked,
            )
        )
    return out


# ── revisione ─────────────────────────────────────────────────────────────────

async def update_revision(
    db: AsyncSession, feature_id: uuid.UUID, revision_id: uuid.UUID, data: TlRevisionUpdate
) -> TlRevisionOut:
    changes = data.model_dump(exclude_unset=True, exclude={"actor_email", "lock_version"})
    jira_entries = await jira_tasks.verify_keys({"product": changes.get("product_issue_key")})
    await resolve_actor(db, data.actor_email)
    if jira_entries:
        # ordine dei lock: feature -> revisione
        feature = await _lock_feature(db, feature_id)
        jira_tasks.merge_cache(feature, jira_entries)
    rev = await _lock_revision(db, feature_id, revision_id)
    _require_draft(rev)
    _require_lock(rev, data.lock_version)
    for key, value in changes.items():
        setattr(rev, key, value)
    rev.lock_version += 1
    await db.commit()
    await db.refresh(rev)
    return await _revision_out(db, rev)


# ── scenari ───────────────────────────────────────────────────────────────────

async def add_scenario(
    db: AsyncSession, feature_id: uuid.UUID, revision_id: uuid.UUID, data: TlScenarioCreate
) -> TlScenarioOut:
    await resolve_actor(db, data.actor_email)
    feature = await _lock_feature(db, feature_id)
    rev = await _lock_revision(db, feature_id, revision_id)
    _require_draft(rev)
    scope_code = (
        await db.execute(select(TlScope.code).where(TlScope.id == feature.scope_id))
    ).scalar_one()
    # A number freed by a scenario removed from the only draft it ever lived in is reused only
    # when the person chooses it; otherwise the scenario takes the next number in sequence.
    scenario = await _pick_scenario(db, feature, scope_code, data.number)
    await db.flush()
    max_pos = (
        await db.execute(
            select(func.coalesce(func.max(TlScenarioContent.position), 0)).where(
                TlScenarioContent.revision_id == rev.id
            )
        )
    ).scalar_one()
    content = TlScenarioContent(
        revision_id=rev.id,
        scenario_id=scenario.id,
        position=max_pos + 1,
        title=data.title,
        kind=data.kind,
        polarity=data.polarity,
        extra_tags=[DEFAULT_STATUS],
        steps="",
    )
    db.add(content)
    rev.lock_version += 1
    await db.commit()
    return _scenario_out(scenario, content)


async def _pick_scenario(
    db: AsyncSession, feature: TlFeature, scope_code: str, wanted: int | None
) -> TlScenario:
    """Identity of a new scenario of `feature` (locked): the next number, or a free one chosen."""
    if wanted is not None and wanted != feature.next_scenario_number:
        free, unused = await _free_scenario_gaps(db, feature, scope_code)
        if wanted not in free:
            raise NumberNotFreeError(wanted)
        if wanted in unused:
            return unused[wanted]
        scenario = TlScenario(
            feature_id=feature.id,
            number=wanted,
            tag=scenario_tag(scope_code, feature.number, wanted),
        )
        db.add(scenario)
        return scenario
    number = feature.next_scenario_number
    feature.next_scenario_number = number + 1
    scenario = TlScenario(
        feature_id=feature.id,
        number=number,
        tag=scenario_tag(scope_code, feature.number, number),
    )
    db.add(scenario)
    return scenario


async def _load_content(
    db: AsyncSession, revision_id: uuid.UUID, scenario_id: uuid.UUID
) -> tuple[TlScenario, TlScenarioContent]:
    row = (
        await db.execute(
            select(TlScenario, TlScenarioContent)
            .join(TlScenarioContent, TlScenarioContent.scenario_id == TlScenario.id)
            .where(
                TlScenarioContent.revision_id == revision_id,
                TlScenario.id == scenario_id,
            )
        )
    ).first()
    if row is None:
        raise ScenarioNotFoundError(str(scenario_id))
    return row[0], row[1]


async def update_scenario(
    db: AsyncSession,
    feature_id: uuid.UUID,
    revision_id: uuid.UUID,
    scenario_id: uuid.UUID,
    data: TlScenarioUpdate,
) -> TlScenarioOut:
    await resolve_actor(db, data.actor_email)
    rev = await _lock_revision(db, feature_id, revision_id)
    scenario, content = await _load_content(db, rev.id, scenario_id)
    _require_draft(rev)
    _require_lock(rev, data.lock_version)
    changes = data.model_dump(
        exclude_unset=True, exclude={"actor_email", "lock_version", "position"}
    )
    for key, value in changes.items():
        setattr(content, key, value)
    if data.position is not None:
        contents = list(
            (
                await db.execute(
                    select(TlScenarioContent)
                    .where(TlScenarioContent.revision_id == rev.id)
                    .order_by(TlScenarioContent.position)
                )
            ).scalars()
        )
        contents.remove(content)
        contents.insert(min(data.position, len(contents) + 1) - 1, content)
        for i, c in enumerate(contents, start=1):
            c.position = i
    rev.lock_version += 1
    await db.commit()
    await db.refresh(content)
    return _scenario_out(scenario, content)


async def remove_scenario(
    db: AsyncSession,
    feature_id: uuid.UUID,
    revision_id: uuid.UUID,
    scenario_id: uuid.UUID,
    actor_email: str,
) -> TlRevisionOut:
    """Toglie il contenuto dalla revisione; identità e numero restano consumati."""
    await resolve_actor(db, actor_email)
    rev = await _lock_revision(db, feature_id, revision_id)
    _, content = await _load_content(db, rev.id, scenario_id)
    _require_draft(rev)
    await db.delete(content)
    await db.flush()
    await _compact_positions(db, rev.id)
    rev.lock_version += 1
    await db.commit()
    await db.refresh(rev)
    return await _revision_out(db, rev)
