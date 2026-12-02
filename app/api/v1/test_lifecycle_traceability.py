"""Requirements traceability endpoints (initiatives, requirements, links, documents, reports)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Response, status

from app.deps import DbDep
from app.schemas.test_lifecycle import (
    TlDocumentCreate,
    TlDocumentOut,
    TlLinkSuggestion,
    TlRequirementCreate,
    TlRequirementLinkSet,
    TlRequirementOut,
    TlRequirementUpdate,
    TlSyncOut,
    TlSyncRequest,
    TlTraceCard,
    TlTraceDetail,
    TlWaive,
)
from app.services.test_lifecycle import confluence_client as confluence_mod
from app.services.test_lifecycle import requirement_sync as sync_svc
from app.services.test_lifecycle import requirements as req_svc
from app.services.test_lifecycle import traceability_report as report_svc
from app.services.test_lifecycle.requirement_parser import RequirementParseError

router = APIRouter()


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, req_svc.RequirementNotFoundError):
        return HTTPException(status_code=404, detail="Requisito non trovato")
    if isinstance(exc, req_svc.RequirementCodeError):
        return HTTPException(
            status_code=409 if exc.conflict else 422,
            detail={"code": "requirement_code", "message": exc.message},
        )
    if isinstance(exc, req_svc.RequirementLockedError):
        return HTTPException(
            status_code=409, detail={"code": "requirement_locked", "message": exc.message}
        )
    raise exc


@router.get("/test-objects/{test_object_id}/requirements", response_model=list[TlRequirementOut])
async def list_requirements(test_object_id: uuid.UUID, db: DbDep) -> list[TlRequirementOut]:
    try:
        return await req_svc.list_requirements(db, test_object_id)
    except req_svc.RequirementNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Test object non trovato") from exc


@router.get("/scopes/{scope_id}/requirements", response_model=list[TlRequirementOut])
async def list_scope_requirements(scope_id: uuid.UUID, db: DbDep) -> list[TlRequirementOut]:
    """Requirements the scenarios of a scope can carry (those of its test object)."""
    try:
        return await req_svc.list_requirements_for_scope(db, scope_id)
    except req_svc.RequirementNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Ambito non trovato") from exc


@router.post(
    "/test-objects/{test_object_id}/requirements",
    response_model=TlRequirementOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_requirement(
    test_object_id: uuid.UUID, body: TlRequirementCreate, db: DbDep
) -> TlRequirementOut:
    try:
        requirement_id = await req_svc.create_requirement(db, test_object_id, body)
    except req_svc.RequirementNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Test object non trovato") from exc
    except (req_svc.RequirementCodeError, req_svc.RequirementLockedError) as exc:
        raise _translate(exc) from exc
    return await req_svc.get_out(db, requirement_id)


@router.patch("/requirements/{requirement_id}", response_model=TlRequirementOut)
async def update_requirement(
    requirement_id: uuid.UUID, body: TlRequirementUpdate, db: DbDep
) -> TlRequirementOut:
    try:
        await req_svc.update_requirement(db, requirement_id, body)
        return await req_svc.get_out(db, requirement_id)
    except (
        req_svc.RequirementNotFoundError,
        req_svc.RequirementCodeError,
        req_svc.RequirementLockedError,
    ) as exc:
        raise _translate(exc) from exc


@router.delete("/requirements/{requirement_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_requirement(requirement_id: uuid.UUID, db: DbDep) -> Response:
    try:
        await req_svc.delete_requirement(db, requirement_id)
    except req_svc.RequirementNotFoundError as exc:
        raise _translate(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/requirements/{requirement_id}/links", response_model=TlRequirementOut)
async def set_requirement_links(
    requirement_id: uuid.UUID, body: TlRequirementLinkSet, db: DbDep
) -> TlRequirementOut:
    try:
        await req_svc.set_links(db, requirement_id, body.ids)
        return await req_svc.get_out(db, requirement_id)
    except (req_svc.RequirementNotFoundError, req_svc.RequirementLockedError) as exc:
        raise _translate(exc) from exc


@router.put("/requirements/{requirement_id}/waive", response_model=TlRequirementOut)
async def waive_requirement(
    requirement_id: uuid.UUID, body: TlWaive, db: DbDep
) -> TlRequirementOut:
    try:
        await req_svc.set_waiver(db, requirement_id, body.testable, body.reason)
        return await req_svc.get_out(db, requirement_id)
    except req_svc.RequirementNotFoundError as exc:
        raise _translate(exc) from exc


@router.post("/requirements/{requirement_id}/acknowledge", response_model=TlRequirementOut)
async def acknowledge_requirement(requirement_id: uuid.UUID, db: DbDep) -> TlRequirementOut:
    try:
        await req_svc.acknowledge(db, requirement_id)
        return await req_svc.get_out(db, requirement_id)
    except req_svc.RequirementNotFoundError as exc:
        raise _translate(exc) from exc


# ── Documents, synchronisation, suggestions ───────────────────────────────────


def _err(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _translate_doc(exc: Exception) -> HTTPException:
    if isinstance(exc, sync_svc.DocumentNotFoundError):
        return HTTPException(status_code=404, detail="Documento non trovato")
    if isinstance(exc, sync_svc.SyncNotFoundError):
        return HTTPException(status_code=404, detail="Sincronizzazione non trovata")
    if isinstance(exc, sync_svc.DocumentUrlError):
        return _err(422, "document_url", str(exc))
    if isinstance(exc, sync_svc.SyncRejectedError):
        return _err(409 if exc.conflict else 422, exc.code, exc.message)
    if isinstance(exc, RequirementParseError):
        return _err(422, "document_unreadable", exc.message)
    if isinstance(exc, confluence_mod.TlConfluenceNotConfigured):
        return _err(503, "confluence_not_configured", f"Integrazione non configurata: {exc}")
    if isinstance(exc, confluence_mod.TlConfluenceError):
        return _err(502, "confluence_error", exc.message)
    raise exc


_DOC_ERRORS = (
    sync_svc.DocumentNotFoundError,
    sync_svc.SyncNotFoundError,
    sync_svc.DocumentUrlError,
    sync_svc.SyncRejectedError,
    RequirementParseError,
    confluence_mod.TlConfluenceNotConfigured,
    confluence_mod.TlConfluenceError,
)


@router.get("/test-objects/{test_object_id}/documents", response_model=list[TlDocumentOut])
async def list_documents(test_object_id: uuid.UUID, db: DbDep) -> list[TlDocumentOut]:
    return await sync_svc.list_documents(db, test_object_id)


@router.post(
    "/test-objects/{test_object_id}/documents",
    response_model=TlDocumentOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_document(
    test_object_id: uuid.UUID, body: TlDocumentCreate, db: DbDep
) -> TlDocumentOut:
    try:
        doc = await sync_svc.add_document(
            db, test_object_id, body.kind, body.url, body.initiative
        )
        return await sync_svc.get_document_out(db, doc.id)
    except _DOC_ERRORS as exc:
        raise _translate_doc(exc) from exc


@router.post("/documents/{document_id}/sync", response_model=TlSyncOut)
async def sync_document(document_id: uuid.UUID, body: TlSyncRequest, db: DbDep) -> TlSyncOut:
    try:
        return await sync_svc.sync_document(
            db, document_id, body.actor_email, initiative=body.initiative
        )
    except _DOC_ERRORS as exc:
        raise _translate_doc(exc) from exc


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: uuid.UUID, db: DbDep) -> Response:
    try:
        await sync_svc.delete_document(db, document_id)
    except _DOC_ERRORS as exc:
        raise _translate_doc(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/test-objects/{test_object_id}/syncs", response_model=list[TlSyncOut])
async def list_syncs(test_object_id: uuid.UUID, db: DbDep) -> list[TlSyncOut]:
    return await sync_svc.list_syncs(db, test_object_id)


@router.post("/syncs/{sync_id}/acknowledge", response_model=TlSyncOut)
async def acknowledge_sync(sync_id: uuid.UUID, db: DbDep) -> TlSyncOut:
    try:
        return await sync_svc.acknowledge_sync(db, sync_id)
    except _DOC_ERRORS as exc:
        raise _translate_doc(exc) from exc


@router.get(
    "/test-objects/{test_object_id}/link-suggestions", response_model=list[TlLinkSuggestion]
)
async def link_suggestions(test_object_id: uuid.UUID, db: DbDep) -> list[TlLinkSuggestion]:
    return await sync_svc.link_suggestions(db, test_object_id)


# ── Reports ───────────────────────────────────────────────────────────────────


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Test object non trovato")


@router.get("/traceability", response_model=list[TlTraceCard])
async def traceability_cards(db: DbDep) -> list[TlTraceCard]:
    return await report_svc.build_cards(db)


@router.get("/traceability/{test_object_id}", response_model=TlTraceDetail)
async def traceability_detail(test_object_id: uuid.UUID, db: DbDep) -> TlTraceDetail:
    try:
        return await report_svc.build_detail(db, test_object_id)
    except report_svc.TestObjectNotFoundError as exc:
        raise _not_found() from exc


@router.get("/traceability/{test_object_id}/csv")
async def traceability_csv(test_object_id: uuid.UUID, db: DbDep) -> Response:
    try:
        detail = await report_svc.build_detail(db, test_object_id)
    except report_svc.TestObjectNotFoundError as exc:
        raise _not_found() from exc
    return Response(
        content=report_svc.to_csv(detail),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{report_svc.csv_filename(detail)}"'
        },
    )
