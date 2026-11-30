"""Requirements of a test object: manual CRUD, SRS to BRD links, waiver, review flags.

The initiative of a requirement is the prefix of its code (`PFM-1` of `PFM-1_BRD_03`).

Imported requirements come from `requirement_sync`; here live the rules shared by both origins.
"""

from __future__ import annotations

import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_lifecycle import (
    TlRequirement,
    TlRequirementDocState,
    TlRequirementImportance,
    TlRequirementKind,
    TlRequirementLink,
    TlRequirementOrigin,
    TlScope,
    TlTestObject,
)
from app.schemas.test_lifecycle import (
    TlRequirementCreate,
    TlRequirementOut,
    TlRequirementUpdate,
)

CODE_RE = re.compile(r"^([A-Za-z0-9]+-\d+)_(BRD|SRS)_(\d{2,})$", re.IGNORECASE)
_DOCUMENT_FIELDS = ("title", "description", "notes", "importance", "req_type", "jira_issue")


class RequirementNotFoundError(Exception):
    pass


class RequirementCodeError(Exception):
    """The code is not valid for the scope (`conflict`: it is already taken)."""

    def __init__(self, message: str, *, conflict: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.conflict = conflict


class RequirementLockedError(Exception):
    """The operation is not allowed on this requirement (origin, kind, scope)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


_PLACEHOLDER_RE = re.compile(r"^([A-Za-z0-9]+-\d+)_X_", re.IGNORECASE)


def initiative_of(code: str) -> str | None:
    """The initiative a requirement code belongs to (`PFM-1_BRD_03` or the placeholder
    `PFM-1_X_REQ-17` of a free-text id -> `PFM-1`)."""
    match = CODE_RE.match(code) or _PLACEHOLDER_RE.match(code)
    return match.group(1) if match else None


def is_standard_code(code: str) -> bool:
    return CODE_RE.match(code) is not None


def check_code(code: str, kind: str) -> str:
    """Validates `code` for a requirement of `kind`: <INITIATIVE>_<KIND>_<NN>."""
    code = code.strip()
    match = CODE_RE.match(code)
    if match is None:
        raise RequirementCodeError(
            f"Codice non valido: atteso <INIZIATIVA>_{kind.upper()}_<NN>, ad esempio "
            f"PFM-1_{kind.upper()}_01 (almeno due cifre)"
        )
    if match.group(2).lower() != kind:
        raise RequirementCodeError(f"Il codice deve contenere _{kind.upper()}_")
    return code


async def _code_taken(db: AsyncSession, code: str, exclude_id: uuid.UUID | None = None) -> bool:
    stmt = select(TlRequirement.id).where(func.lower(TlRequirement.code) == code.lower())
    if exclude_id is not None:
        stmt = stmt.where(TlRequirement.id != exclude_id)
    return (await db.execute(stmt.limit(1))).first() is not None


async def _test_object(db: AsyncSession, test_object_id: uuid.UUID) -> TlTestObject:
    row = await db.get(TlTestObject, test_object_id)
    if row is None:
        raise RequirementNotFoundError(str(test_object_id))
    return row


async def _get(db: AsyncSession, requirement_id: uuid.UUID) -> TlRequirement:
    row = (
        await db.execute(
            select(TlRequirement)
            .where(TlRequirement.id == requirement_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None:
        raise RequirementNotFoundError(str(requirement_id))
    return row


async def _link_maps(
    db: AsyncSession, test_object_id: uuid.UUID
) -> tuple[dict[uuid.UUID, list[uuid.UUID]], dict[uuid.UUID, list[uuid.UUID]]]:
    """(srs -> brd ids, brd -> srs ids) of the test object."""
    rows = (
        await db.execute(
            select(TlRequirementLink.srs_id, TlRequirementLink.brd_id)
            .join(TlRequirement, TlRequirement.id == TlRequirementLink.srs_id)
            .where(TlRequirement.test_object_id == test_object_id)
            .order_by(TlRequirementLink.id)
        )
    ).all()
    by_srs: dict[uuid.UUID, list[uuid.UUID]] = {}
    by_brd: dict[uuid.UUID, list[uuid.UUID]] = {}
    for srs_id, brd_id in rows:
        by_srs.setdefault(srs_id, []).append(brd_id)
        by_brd.setdefault(brd_id, []).append(srs_id)
    return by_srs, by_brd


def to_out(
    row: TlRequirement,
    by_srs: dict[uuid.UUID, list[uuid.UUID]],
    by_brd: dict[uuid.UUID, list[uuid.UUID]],
) -> TlRequirementOut:
    out = TlRequirementOut.model_validate(row)
    out.initiative = initiative_of(row.code)
    out.nonstandard_code = row.origin == TlRequirementOrigin.DOCUMENT and not is_standard_code(
        row.code
    )
    out.brd_ids = by_srs.get(row.id, [])
    out.srs_ids = by_brd.get(row.id, [])
    return out


async def get_out(db: AsyncSession, requirement_id: uuid.UUID) -> TlRequirementOut:
    row = (
        await db.execute(select(TlRequirement).where(TlRequirement.id == requirement_id))
    ).scalar_one_or_none()
    if row is None:
        raise RequirementNotFoundError(str(requirement_id))
    by_srs, by_brd = await _link_maps(db, row.test_object_id)
    return to_out(row, by_srs, by_brd)


async def list_requirements(db: AsyncSession, test_object_id: uuid.UUID) -> list[TlRequirementOut]:
    """Requirements of the test object, by kind and code."""
    await _test_object(db, test_object_id)
    rows = (
        await db.execute(
            select(TlRequirement)
            .where(TlRequirement.test_object_id == test_object_id)
            .order_by(TlRequirement.kind, func.lower(TlRequirement.code))
        )
    ).scalars()
    by_srs, by_brd = await _link_maps(db, test_object_id)
    return [to_out(r, by_srs, by_brd) for r in rows]


async def list_requirements_for_scope(
    db: AsyncSession, scope_id: uuid.UUID
) -> list[TlRequirementOut]:
    """Requirements the scenarios of a scope can be tagged with: those of its test object."""
    scope = await db.get(TlScope, scope_id)
    if scope is None:
        raise RequirementNotFoundError(str(scope_id))
    if scope.test_object_id is None:
        return []
    return await list_requirements(db, scope.test_object_id)


async def create_requirement(
    db: AsyncSession, test_object_id: uuid.UUID, data: TlRequirementCreate
) -> uuid.UUID:
    await _test_object(db, test_object_id)
    code = check_code(data.code, data.kind)
    if await _code_taken(db, code):
        raise RequirementCodeError("Esiste già un requisito con questo codice", conflict=True)
    row = TlRequirement(
        test_object_id=test_object_id,
        kind=TlRequirementKind(data.kind),
        code=code,
        title=data.title,
        description=data.description,
        notes=data.notes,
        importance=TlRequirementImportance(data.importance),
        req_type=data.req_type if data.kind == "srs" else None,
        jira_issue=data.jira_issue,
        origin=TlRequirementOrigin.MANUAL,
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise RequirementCodeError(
            "Esiste già un requisito con questo codice", conflict=True
        ) from exc
    return row.id


async def update_requirement(
    db: AsyncSession, requirement_id: uuid.UUID, data: TlRequirementUpdate
) -> None:
    row = await _get(db, requirement_id)
    changes = data.model_dump(exclude_unset=True)
    from_document = row.origin == TlRequirementOrigin.DOCUMENT
    if from_document and any(f in changes for f in _DOCUMENT_FIELDS):
        await db.rollback()
        raise RequirementLockedError(
            "Il requisito viene dal documento: modificalo nel documento e sincronizza"
        )
    if "code" in changes and changes["code"] is not None:
        if from_document and is_standard_code(row.code):
            await db.rollback()
            raise RequirementLockedError("Il codice viene dal documento")
        try:
            code = check_code(changes["code"], row.kind.value)
        except RequirementCodeError:
            await db.rollback()
            raise
        if code.lower() != row.code.lower() and await _code_taken(db, code, row.id):
            await db.rollback()
            raise RequirementCodeError("Esiste già un requisito con questo codice", conflict=True)
        row.code = code
    for field in _DOCUMENT_FIELDS:
        if field in changes:
            value = changes[field]
            if field == "importance":
                value = TlRequirementImportance(value)
            if field == "req_type" and row.kind != TlRequirementKind.SRS:
                continue
            setattr(row, field, value)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise RequirementCodeError(
            "Esiste già un requisito con questo codice", conflict=True
        ) from exc


async def delete_requirement(db: AsyncSession, requirement_id: uuid.UUID) -> None:
    row = await _get(db, requirement_id)
    await db.delete(row)
    await db.commit()


async def set_links(db: AsyncSession, srs_id: uuid.UUID, brd_ids: list[uuid.UUID]) -> None:
    srs = await _get(db, srs_id)
    if srs.kind != TlRequirementKind.SRS:
        await db.rollback()
        raise RequirementLockedError("Solo un SRS può essere collegato a dei BRD")
    wanted = list(dict.fromkeys(brd_ids))
    brds = (
        list(
            (await db.execute(select(TlRequirement).where(TlRequirement.id.in_(wanted)))).scalars()
        )
        if wanted
        else []
    )
    if len(brds) != len(wanted) or any(
        b.kind != TlRequirementKind.BRD or b.test_object_id != srs.test_object_id for b in brds
    ):
        await db.rollback()
        raise RequirementLockedError("Si può collegare solo a BRD dello stesso test object")
    existing = {
        link.brd_id: link
        for link in (
            await db.execute(select(TlRequirementLink).where(TlRequirementLink.srs_id == srs_id))
        ).scalars()
    }
    for brd_id, link in existing.items():
        if brd_id not in wanted:
            await db.delete(link)
    for brd_id in wanted:
        if brd_id not in existing:
            db.add(TlRequirementLink(srs_id=srs_id, brd_id=brd_id))
    await db.commit()


async def set_waiver(
    db: AsyncSession, requirement_id: uuid.UUID, testable: bool, reason: str | None
) -> None:
    row = await _get(db, requirement_id)
    row.testable = testable
    row.waiver_reason = None if testable else ((reason or "").strip() or None)
    await db.commit()


async def acknowledge(db: AsyncSession, requirement_id: uuid.UUID) -> None:
    """Accepts a change of the document: clears `changed` and the "tests to review" flag.

    `missing_in_document` is not cleared: it ends when the code is back in the document or
    the requirement is deleted.
    """
    row = await _get(db, requirement_id)
    row.review_needed = False
    if row.doc_state == TlRequirementDocState.CHANGED:
        row.doc_state = TlRequirementDocState.IN_SYNC
    await db.commit()
