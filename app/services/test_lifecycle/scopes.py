from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_lifecycle import TlFeature, TlFeatureStatus, TlRequirement, TlScope
from app.schemas.test_lifecycle import TlScopeCreate, TlScopeOut, TlScopeUpdate
from app.services.test_lifecycle import history, jira_tasks, nrt
from app.services.test_lifecycle.advisory_lock import try_advisory_lock
from app.services.test_lifecycle.alias_guard import code_held_by_aliases
from app.services.test_lifecycle.deletable import undeletable_clause
from app.services.test_lifecycle.display_status import (
    display_status,
    is_running,
    working_statuses,
)


class ScopeNotFoundError(Exception):
    pass


class ScopeCodeConflictError(Exception):
    pass


class ScopePrefixConflictError(Exception):
    pass


class ScopePrefixFrozenError(Exception):
    """The requirement prefix cannot change once the scope has requirements."""


class ScopeLinkError(Exception):
    """The link to an initiative is not valid (`message` is shown to the user, in Italian)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ScopeCodeBlockedError(Exception):
    """The new code cannot be applied: some features cannot be adapted. `blocked` lists them."""

    def __init__(self, blocked: list[dict]) -> None:
        super().__init__(", ".join(b["code"] for b in blocked))
        self.blocked = blocked


_SHOWN = (
    TlFeatureStatus.DRAFT,
    TlFeatureStatus.IN_REVIEW,
    TlFeatureStatus.DESIGNED,
    TlFeatureStatus.IMPLEMENTED,
)


def _empty_counts() -> dict[str, int]:
    return {s.value: 0 for s in _SHOWN}


async def _counts(
    db: AsyncSession, scope_ids: list[uuid.UUID] | None = None
) -> dict[uuid.UUID, tuple[dict[str, int], int]]:
    """Per scope: features by status shown, and how many of them NRT runs (a badge)."""
    stmt = select(TlFeature)
    if scope_ids is not None:
        stmt = stmt.where(TlFeature.scope_id.in_(scope_ids))
    features = list((await db.execute(stmt)).scalars())
    working = await working_statuses(db, features)
    out: dict[uuid.UUID, tuple[dict[str, int], int]] = {}
    for f in features:
        counts, running = out.setdefault(f.scope_id, (_empty_counts(), 0))
        counts[display_status(f.status, working.get(f.id)).value] += 1
        out[f.scope_id] = (counts, running + int(is_running(f.status)))
    return out


async def _blocked_scope_ids(
    db: AsyncSession, scope_ids: list[uuid.UUID] | None = None
) -> set[uuid.UUID]:
    """Scopes holding at least one feature that cannot be deleted."""
    stmt = select(TlFeature.scope_id).where(undeletable_clause()).distinct()
    if scope_ids is not None:
        stmt = stmt.where(TlFeature.scope_id.in_(scope_ids))
    return set((await db.execute(stmt)).scalars())


def to_out(
    scope: TlScope,
    counts: tuple[dict[str, int], int] | None = None,
    deletable: bool = True,
) -> TlScopeOut:
    counts, running = counts or (_empty_counts(), 0)
    out = TlScopeOut.model_validate(scope)
    out.status_counts = counts
    out.running_count = running
    out.feature_count = sum(counts.values())
    out.deletable = deletable
    return out


async def list_scopes(db: AsyncSession) -> list[TlScopeOut]:
    scopes = list((await db.execute(select(TlScope).order_by(func.lower(TlScope.code)))).scalars())
    counts = await _counts(db)
    rates = await nrt.scope_pass_rates(db)
    blocked = await _blocked_scope_ids(db)
    outs = [to_out(s, counts.get(s.id), s.id not in blocked) for s in scopes]
    for out in outs:
        out.nrt_pass_rate = rates.get(out.id)
    return outs


async def get_scope_out(db: AsyncSession, scope: TlScope) -> TlScopeOut:
    blocked = await _blocked_scope_ids(db, [scope.id])
    return to_out(scope, (await _counts(db, [scope.id])).get(scope.id), scope.id not in blocked)


async def _code_taken(db: AsyncSession, code: str, exclude_id: uuid.UUID | None = None) -> bool:
    stmt = select(TlScope.id).where(func.lower(TlScope.code) == code.lower())
    if exclude_id is not None:
        stmt = stmt.where(TlScope.id != exclude_id)
    return (await db.execute(stmt.limit(1))).first() is not None


async def create_scope(db: AsyncSession, data: TlScopeCreate) -> TlScope:
    # Epic QA verificata su Jira prima di aprire la transazione
    await jira_tasks.verify_keys({"epic": data.jira_qa_epic_key}, epics={"epic"})
    if await _code_taken(db, data.code) or await code_held_by_aliases(db, data.code):
        raise ScopeCodeConflictError(data.code)
    if (
        data.requirement_prefix is not None
        and (
            await db.execute(
                select(TlScope.id).where(
                    func.lower(TlScope.requirement_prefix) == data.requirement_prefix.lower()
                )
            )
        ).first()
    ):
        raise ScopePrefixConflictError(data.requirement_prefix)
    await _check_link(db, None, data.model_dump(exclude_unset=True), prefix=data.requirement_prefix)
    scope = TlScope(**data.model_dump())
    db.add(scope)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ScopeCodeConflictError(data.code) from exc
    await db.refresh(scope)
    return scope


async def update_scope(db: AsyncSession, scope_id: uuid.UUID, data: TlScopeUpdate) -> TlScope:
    if data.jira_qa_epic_key:
        await jira_tasks.verify_keys({"epic": data.jira_qa_epic_key}, epics={"epic"})
    # Lock della riga: create_feature blocca lo stesso ambito, quindi il controllo
    # "nessuna feature" resta valido fino al commit.
    scope = (
        await db.execute(
            select(TlScope)
            .where(TlScope.id == scope_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if scope is None:
        raise ScopeNotFoundError(str(scope_id))
    changes = data.model_dump(exclude_unset=True)
    await _check_prefix_change(db, scope, changes)
    if "requirement_scope_id" in changes or "requirement_prefix" in changes:
        try:
            await _check_link(
                db,
                scope,
                changes,
                prefix=changes.get("requirement_prefix", scope.requirement_prefix),
            )
        except ScopeLinkError:
            await db.rollback()
            raise
    new_code = changes.get("code")
    renamed = new_code is not None and new_code != scope.code
    if not renamed:
        changes.pop("code", None)
    elif await _code_taken(db, new_code, exclude_id=scope_id) or await code_held_by_aliases(
        db, new_code, own_scope_id=scope_id
    ):
        raise ScopeCodeConflictError(new_code)
    if not renamed:
        for key, value in changes.items():
            setattr(scope, key, value)
        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            raise ScopeCodeConflictError(str(new_code)) from exc
        await db.refresh(scope)
        return scope
    await _rename_code(db, scope, changes)
    await db.refresh(scope)
    return scope


async def _check_link(
    db: AsyncSession, scope: TlScope | None, changes: dict, *, prefix: str | None
) -> None:
    """Validates the link of a scope to an initiative (and the prefix it would have next to it).

    A scope is an initiative (it has a prefix) or a contributor (it points to one), never both;
    the target must be an initiative that does not point elsewhere; an initiative in use cannot lose
    its prefix. `prefix` is the prefix the scope will have after the change.
    """
    target_id = changes.get("requirement_scope_id", scope.requirement_scope_id if scope else None)
    if target_id is not None:
        if scope is not None and target_id == scope.id:
            raise ScopeLinkError("Un ambito non può puntare a se stesso")
        target = await db.get(TlScope, target_id)
        if target is None or not target.requirement_prefix:
            raise ScopeLinkError("L'ambito scelto non è un'iniziativa: manca il prefisso requisiti")
        if target.requirement_scope_id is not None:
            raise ScopeLinkError("L'ambito scelto punta già a un'altra iniziativa")
        if prefix:
            raise ScopeLinkError(
                "Un ambito con un prefisso requisiti proprio non può puntare a un'altra iniziativa"
            )
    if scope is not None:
        pointed_at = (
            await db.execute(
                select(TlScope.id).where(TlScope.requirement_scope_id == scope.id).limit(1)
            )
        ).first() is not None
        if pointed_at and not prefix:
            raise ScopeLinkError(
                "Altri ambiti puntano a questa iniziativa: tolgi prima i collegamenti"
            )
        if pointed_at and target_id is not None:
            raise ScopeLinkError(
                "Altri ambiti puntano a questo ambito: non può puntare a sua volta"
            )


async def _check_prefix_change(db: AsyncSession, scope: TlScope, changes: dict) -> None:
    """Validates a change of the requirement prefix (called under the scope row lock)."""
    if "requirement_prefix" not in changes:
        return
    new = changes["requirement_prefix"]
    old = scope.requirement_prefix
    if (new or "").lower() == (old or "").lower():
        changes.pop("requirement_prefix")
        return
    existing = select(TlRequirement.id).where(TlRequirement.scope_id == scope.id).limit(1)
    has_requirements = (await db.execute(existing)).first() is not None
    if has_requirements:
        await db.rollback()
        raise ScopePrefixFrozenError(old or "")
    if new is not None:
        same_prefix = select(TlScope.id).where(
            func.lower(TlScope.requirement_prefix) == new.lower(), TlScope.id != scope.id
        )
        if (await db.execute(same_prefix.limit(1))).first() is not None:
            await db.rollback()
            raise ScopePrefixConflictError(new)


async def _rename_code(db: AsyncSession, scope: TlScope, changes: dict) -> None:
    """Applies `changes` (new code included): every feature takes the identifiers of the new code.

    All or nothing: a feature that cannot be adapted (its identifiers are already on the
    repository) refuses the rename with the list of the blocking features. Not while a
    migration runs.
    """
    from app.services.test_lifecycle import rekey
    from app.services.test_lifecycle.migration import LOCK_KEY

    old_code = scope.code
    async with try_advisory_lock(db, LOCK_KEY) as got:
        if not got:
            await db.rollback()
            raise rekey.MigrationRunningError
        features = list(
            (
                await db.execute(
                    select(TlFeature)
                    .where(TlFeature.scope_id == scope.id)
                    .order_by(TlFeature.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        )
        blocked = []
        for f in features:
            reasons = await rekey.adapt_blockers(db, f)
            if reasons:
                blocked.append({"feature_id": f.id, "code": f.code, "reasons": reasons})
        if blocked:
            await db.rollback()
            raise ScopeCodeBlockedError(blocked)
        for key, value in changes.items():
            setattr(scope, key, value)
        for f in features:
            old_feature_code = f.code
            _, new_feature_code = await rekey.adapt_feature(db, f, scope, f.number)
            history.record_event(
                db,
                f.id,
                "tl.feature.moved",
                None,
                {
                    "old_scope": old_code,
                    "new_scope": scope.code,
                    "old_code": old_feature_code,
                    "new_code": new_feature_code,
                    "adapted": True,
                },
            )
        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            raise ScopeCodeConflictError(scope.code) from exc
