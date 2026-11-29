"""Requirement documents: registration, synchronisation from Confluence, diff and suggestions.

A sync is one transaction and reads Confluence before writing anything. Requirements that left the
document are flagged, never deleted; manual requirements are never touched; a change stays
`changed` until somebody acknowledges it.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_lifecycle import (
    TlDocumentKind,
    TlRequirement,
    TlRequirementDocState,
    TlRequirementDocument,
    TlRequirementImportance,
    TlRequirementKind,
    TlRequirementLink,
    TlRequirementOrigin,
    TlRequirementSync,
    TlScope,
)
from app.schemas.test_lifecycle import (
    TlDocumentOut,
    TlLinkSuggestion,
    TlSyncDiff,
    TlSyncOut,
)
from app.services.test_lifecycle import confluence_client as confluence_mod
from app.services.test_lifecycle.requirement_parser import (
    ParsedRequirement,
    parse_requirements_page,
)
from app.services.test_lifecycle.requirements import CODE_RE
from app.services.test_lifecycle.traceability import initiative_scope_ids

_PAGE_ID_RE = re.compile(r"/pages/(\d+)(?:/|$|\?)")
_PAGE_ID_QUERY_RE = re.compile(r"[?&]pageId=(\d+)")
_HASHED = ("title", "description", "importance", "req_type")


class DocumentNotFoundError(Exception):
    pass


class DocumentUrlError(Exception):
    pass


class DocumentScopeError(Exception):
    """The scope cannot hold documents (no requirement prefix)."""


class SyncRejectedError(Exception):
    """The document cannot be applied; `conflict` marks code clashes (409) vs bad content (422)."""

    def __init__(self, message: str, *, conflict: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.conflict = conflict


class SyncNotFoundError(Exception):
    pass


def page_id_of(url: str) -> str:
    match = _PAGE_ID_RE.search(url) or _PAGE_ID_QUERY_RE.search(url)
    if match is None:
        raise DocumentUrlError("Link non valido: atteso l'indirizzo di una pagina Confluence")
    return match.group(1)


def _doc_out(doc: TlRequirementDocument, count: int = 0) -> TlDocumentOut:
    out = TlDocumentOut.model_validate(doc)
    out.requirement_count = count
    return out


async def _counts(db: AsyncSession, scope_id: uuid.UUID) -> dict[uuid.UUID, int]:
    rows = (
        await db.execute(
            select(TlRequirement.document_id, func.count())
            .where(TlRequirement.scope_id == scope_id, TlRequirement.document_id.is_not(None))
            .group_by(TlRequirement.document_id)
        )
    ).all()
    return {doc_id: n for doc_id, n in rows}


async def list_documents(db: AsyncSession, scope_id: uuid.UUID) -> list[TlDocumentOut]:
    docs = (
        await db.execute(
            select(TlRequirementDocument)
            .where(TlRequirementDocument.scope_id == scope_id)
            .order_by(TlRequirementDocument.kind, TlRequirementDocument.created_at)
        )
    ).scalars()
    counts = await _counts(db, scope_id)
    return [_doc_out(d, counts.get(d.id, 0)) for d in docs]


async def add_document(
    db: AsyncSession, scope_id: uuid.UUID, kind: str, url: str
) -> TlRequirementDocument:
    scope = await db.get(TlScope, scope_id)
    if scope is None:
        raise DocumentNotFoundError(str(scope_id))
    if not scope.requirement_prefix:
        raise DocumentScopeError("Imposta prima il prefisso requisiti dell'ambito")
    url = url.strip()
    page_id = page_id_of(url)
    doc_kind = TlDocumentKind(kind)
    existing = list(
        (
            await db.execute(
                select(TlRequirementDocument).where(
                    TlRequirementDocument.scope_id == scope_id,
                    TlRequirementDocument.kind == doc_kind,
                )
            )
        ).scalars()
    )
    if doc_kind == TlDocumentKind.BRD and existing:
        doc = existing[0]  # one BRD per scope: a new link replaces the source
        doc.url, doc.confluence_page_id = url, page_id
    else:
        doc = next((d for d in existing if d.confluence_page_id == page_id), None)
        if doc is None:
            doc = TlRequirementDocument(
                scope_id=scope_id, kind=doc_kind, url=url, confluence_page_id=page_id
            )
            db.add(doc)
        else:
            doc.url = url
    await db.commit()
    await db.refresh(doc)
    return doc


async def get_document_out(db: AsyncSession, document_id: uuid.UUID) -> TlDocumentOut:
    doc = await db.get(TlRequirementDocument, document_id)
    if doc is None:
        raise DocumentNotFoundError(str(document_id))
    return _doc_out(doc, (await _counts(db, doc.scope_id)).get(doc.id, 0))


async def delete_document(db: AsyncSession, document_id: uuid.UUID) -> None:
    doc = await db.get(TlRequirementDocument, document_id)
    if doc is None:
        raise DocumentNotFoundError(str(document_id))
    await db.execute(
        update(TlRequirement)
        .where(TlRequirement.document_id == document_id)
        .values(
            origin=TlRequirementOrigin.MANUAL,
            doc_state=None,
            doc_ref=None,
            content_hash=None,
            document_id=None,
            review_needed=False,
        )
    )
    await db.delete(doc)
    await db.commit()


def _content_hash(parsed: ParsedRequirement | TlRequirement) -> str:
    def value(name: str) -> str:
        v = getattr(parsed, name)
        return "" if v is None else getattr(v, "value", v)

    return hashlib.sha256("\x1f".join(value(n) for n in _HASHED).encode()).hexdigest()


def _snapshot(source: ParsedRequirement | TlRequirement) -> dict[str, Any]:
    out = {}
    for name in _HASHED:
        v = getattr(source, name)
        out[name] = None if v is None else getattr(v, "value", v)
    return out


_DOC_REF_MAX = 128
_CODE_MAX = 64


def _ref(parsed: ParsedRequirement) -> str:
    return parsed.doc_ref[:_DOC_REF_MAX]


def _placeholder_code(doc_ref: str, prefix: str) -> str:
    """Code of a requirement whose document id is not a valid tag: namespaced by the initiative, so
    two initiatives can use the same free-text id, until the user assigns a real code."""
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", doc_ref).strip("-") or "id"
    return f"{prefix}_X_{slug}"[:_CODE_MAX]


def _code_for(parsed: ParsedRequirement, doc_kind: str, prefix: str) -> tuple[str, bool]:
    """(code, is_standard) of a parsed requirement; raises for ids of another initiative."""
    match = CODE_RE.match(parsed.doc_ref)
    if match is None:
        if doc_kind == "brd":
            raise SyncRejectedError(f"Identificativo non valido nel documento: {parsed.doc_ref}")
        return _placeholder_code(parsed.doc_ref, prefix), False
    if match.group(1).lower() != prefix.lower():
        raise SyncRejectedError(
            f"Il documento contiene identificativi con prefisso {match.group(1)} "
            f"({parsed.doc_ref}) ma l'ambito usa {prefix}"
        )
    if match.group(2).lower() != doc_kind:
        raise SyncRejectedError(
            f"{parsed.doc_ref} non è un identificativo {doc_kind.upper()} "
            "valido per questo documento"
        )
    return parsed.doc_ref, True


async def _tagged_codes(db: AsyncSession, scope_id: uuid.UUID, codes: list[str]) -> set[str]:
    """Lower-case requirement codes (among `codes`) carried by any scenario of the initiative
    (its own scope and the scopes that contribute to it)."""
    if not codes:
        return set()
    scope_ids = await initiative_scope_ids(db, scope_id)
    rows = await db.execute(
        text(
            "SELECT DISTINCT lower(t.v) FROM qachub.tl_scenario_contents c "
            "JOIN qachub.tl_scenarios s ON s.id = c.scenario_id "
            "JOIN qachub.tl_features f ON f.id = s.feature_id "
            "CROSS JOIN LATERAL jsonb_array_elements_text(c.extra_tags) AS t(v) "
            "WHERE f.scope_id = ANY(:scope_ids) AND lower(t.v) = ANY(:codes)"
        ),
        {"scope_ids": scope_ids, "codes": [c.lower() for c in codes]},
    )
    return {r[0] for r in rows}


def _sync_out(row: TlRequirementSync, warnings: list[str] | None = None) -> TlSyncOut:
    diff = dict(row.diff or {})
    stored_warnings = diff.pop("warnings", [])
    return TlSyncOut(
        id=row.id,
        scope_id=row.scope_id,
        document_id=row.document_id,
        actor=row.actor,
        created_at=row.created_at,
        acknowledged_at=row.acknowledged_at,
        diff=TlSyncDiff(**diff),
        warnings=warnings if warnings is not None else stored_warnings,
    )


async def sync_document(
    db: AsyncSession, document_id: uuid.UUID, actor_email: str | None, client: Any = None
) -> TlSyncOut:
    doc = await db.get(TlRequirementDocument, document_id)
    if doc is None:
        raise DocumentNotFoundError(str(document_id))
    scope = await db.get(TlScope, doc.scope_id)
    prefix = scope.requirement_prefix if scope else None
    if scope is None or not prefix:
        raise DocumentScopeError("Imposta prima il prefisso requisiti dell'ambito")
    scope_id, doc_id, kind = scope.id, doc.id, doc.kind.value
    page_id = doc.confluence_page_id or page_id_of(doc.url)
    # nothing is written before the page is read and understood
    await db.rollback()
    page = await (client or confluence_mod.get_confluence_client()).get_page(page_id)
    parsed = parse_requirements_page(page.storage, kind)  # RequirementParseError

    entries = [(p, *_code_for(p, kind, prefix)) for p in parsed.requirements]

    # the document may have been removed while Confluence was read; lock it against a parallel sync
    doc = (
        await db.execute(
            select(TlRequirementDocument)
            .where(TlRequirementDocument.id == doc_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if doc is None:
        await db.rollback()
        raise DocumentNotFoundError(str(doc_id))
    rows = list(
        (
            await db.execute(
                select(TlRequirement)
                .where(TlRequirement.document_id == doc_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    by_ref = {(r.doc_ref or r.code).lower(): r for r in rows}
    by_code = {r.code.lower(): r for r in rows}

    def match(p: ParsedRequirement, code: str) -> TlRequirement | None:
        # a row whose code the user assigned is found again when the document adopts that code
        return by_ref.get(_ref(p).lower()) or by_code.get(code.lower())

    new_codes = [code for p, code, _ in entries if match(p, code) is None]
    taken = {
        c.lower()
        for c in (
            await db.execute(
                select(TlRequirement.code).where(
                    func.lower(TlRequirement.code).in_([c.lower() for c in new_codes])
                )
            )
        ).scalars()
    }
    if taken:
        clashing = sorted(c for c in new_codes if c.lower() in taken)
        await db.rollback()
        raise SyncRejectedError(
            "Codici già usati da altri requisiti: " + ", ".join(clashing), conflict=True
        )

    diff: dict[str, Any] = {"added": [], "changed": [], "removed": []}
    seen: set[uuid.UUID] = set()
    changed_rows: list[TlRequirement] = []
    for p, code, _standard in entries:
        row = match(p, code)
        if row is not None:
            seen.add(row.id)
            row.doc_ref = _ref(p)
        if row is None:
            db.add(
                TlRequirement(
                    scope_id=scope_id,
                    document_id=doc_id,
                    kind=TlRequirementKind(kind),
                    code=code,
                    doc_ref=_ref(p),
                    title=p.title,
                    description=p.description,
                    notes=p.notes,
                    importance=TlRequirementImportance(p.importance or "should"),
                    req_type=p.req_type if kind == "srs" else None,
                    jira_issue=p.jira_issue,
                    origin=TlRequirementOrigin.DOCUMENT,
                    doc_state=TlRequirementDocState.IN_SYNC,
                    content_hash=_content_hash(
                        ParsedRequirement(
                            p.doc_ref,
                            p.title,
                            p.description,
                            p.importance or "should",
                            p.req_type if kind == "srs" else None,
                            None,
                            "",
                        )
                    ),
                )
            )
            diff["added"].append(code)
            continue
        importance = p.importance or row.importance.value
        incoming = ParsedRequirement(
            p.doc_ref,
            p.title,
            p.description,
            importance,
            p.req_type if kind == "srs" else None,
            p.jira_issue,
            p.notes,
        )
        if _content_hash(incoming) != row.content_hash:
            before = _snapshot(row)
            after = _snapshot(incoming)
            diff["changed"].append(
                {
                    "code": row.code,
                    "before": {k: before[k] for k in before if before[k] != after[k]},
                    "after": {k: after[k] for k in after if before[k] != after[k]},
                }
            )
            row.title, row.description = incoming.title, incoming.description
            row.importance = TlRequirementImportance(importance)
            row.req_type = incoming.req_type
            row.content_hash = _content_hash(incoming)
            row.doc_state = TlRequirementDocState.CHANGED
            changed_rows.append(row)
        elif row.doc_state == TlRequirementDocState.MISSING_IN_DOCUMENT:
            row.doc_state = TlRequirementDocState.IN_SYNC  # it is back, unchanged
        row.notes, row.jira_issue = incoming.notes, incoming.jira_issue
    for row in rows:
        if row.id not in seen and row.doc_state != TlRequirementDocState.MISSING_IN_DOCUMENT:
            row.doc_state = TlRequirementDocState.MISSING_IN_DOCUMENT
            diff["removed"].append(row.code)

    tagged = await _tagged_codes(db, scope_id, [r.code for r in changed_rows])
    for row in changed_rows:
        if row.code.lower() in tagged:
            row.review_needed = True

    now = datetime.now(UTC)
    doc.title, doc.doc_version = page.title, page.version
    doc.last_synced_at, doc.last_synced_by = now, actor_email
    nothing = not (diff["added"] or diff["changed"] or diff["removed"])
    record = TlRequirementSync(
        scope_id=scope_id,
        document_id=doc_id,
        actor=actor_email or "system",
        diff={**diff, "warnings": parsed.warnings},
        acknowledged_at=now if nothing else None,
    )
    db.add(record)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise SyncRejectedError(
            "Un'altra sincronizzazione ha modificato gli stessi requisiti: riprova", conflict=True
        ) from exc
    await db.refresh(record)
    return _sync_out(record)


async def list_syncs(db: AsyncSession, scope_id: uuid.UUID, limit: int = 20) -> list[TlSyncOut]:
    rows = (
        await db.execute(
            select(TlRequirementSync)
            .where(TlRequirementSync.scope_id == scope_id)
            .order_by(TlRequirementSync.created_at.desc(), TlRequirementSync.id)
            .limit(limit)
        )
    ).scalars()
    return [_sync_out(r) for r in rows]


async def acknowledge_sync(db: AsyncSession, sync_id: uuid.UUID) -> TlSyncOut:
    row = await db.get(TlRequirementSync, sync_id)
    if row is None:
        raise SyncNotFoundError(str(sync_id))
    if row.acknowledged_at is None:
        row.acknowledged_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(row)
    return _sync_out(row)


async def link_suggestions(db: AsyncSession, scope_id: uuid.UUID) -> list[TlLinkSuggestion]:
    """SRS that quote a BRD of the scope in their text or notes and are not linked to it yet."""
    rows = list(
        (
            await db.execute(select(TlRequirement).where(TlRequirement.scope_id == scope_id))
        ).scalars()
    )
    srs_rows = [r for r in rows if r.kind == TlRequirementKind.SRS]
    brd_rows = [r for r in rows if r.kind == TlRequirementKind.BRD]
    linked = {
        (link.srs_id, link.brd_id)
        for link in (
            await db.execute(
                select(TlRequirementLink)
                .join(TlRequirement, TlRequirement.id == TlRequirementLink.srs_id)
                .where(TlRequirement.scope_id == scope_id)
            )
        ).scalars()
    }
    out: list[TlLinkSuggestion] = []
    for srs in sorted(srs_rows, key=lambda r: r.code.lower()):
        haystack = f"{srs.title}\n{srs.description}\n{srs.notes}".lower()
        for brd in sorted(brd_rows, key=lambda r: r.code.lower()):
            if (srs.id, brd.id) in linked:
                continue
            if re.search(
                rf"(?<![A-Za-z0-9_]){re.escape(brd.code.lower())}(?![A-Za-z0-9_])", haystack
            ):
                out.append(
                    TlLinkSuggestion(
                        srs_id=srs.id, srs_code=srs.code, brd_id=brd.id, brd_code=brd.code
                    )
                )
    return out
