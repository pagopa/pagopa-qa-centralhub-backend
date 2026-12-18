"""Test objects (components under test) the Test Lifecycle scopes are linked to."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException

from app.deps import DbDep
from app.schemas.test_lifecycle import TlTestObjectCreate, TlTestObjectOut, TlTestObjectPatch
from app.services.test_lifecycle import test_objects as svc

router = APIRouter()


@router.get("/test-objects", response_model=list[TlTestObjectOut])
async def list_test_objects(db: DbDep) -> list[TlTestObjectOut]:
    return await svc.list_candidates(db)


@router.get("/result-suites", response_model=list[str])
async def list_result_suites(db: DbDep) -> list[str]:
    """Test suite names the results carry: what a traceability object can take results from."""
    return await svc.result_suite_names(db)


@router.post("/test-objects", response_model=TlTestObjectOut, status_code=201)
async def declare_test_object(body: TlTestObjectCreate, db: DbDep) -> TlTestObjectOut:
    """Declares a test object before any test result carries its name."""
    try:
        return await svc.declare(db, body.name)
    except svc.TestObjectExistsError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "test_object_exists",
                "message": "Esiste già un test object con questo nome",
            },
        ) from exc


@router.patch("/test-objects/{test_object_id}", response_model=TlTestObjectOut)
async def patch_test_object(
    test_object_id: uuid.UUID, body: TlTestObjectPatch, db: DbDep
) -> TlTestObjectOut:
    try:
        return await svc.update(db, test_object_id, body.model_dump(include=body.model_fields_set))
    except svc.TestObjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Test object non trovato") from exc
    except svc.TestObjectUnknownError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "test_object_unknown",
                "message": "Suite sconosciuta: scegline una tra quelle con risultati",
            },
        ) from exc


@router.delete("/test-objects/{test_object_id}", status_code=204)
async def delete_test_object(test_object_id: uuid.UUID, db: DbDep) -> None:
    """Deletes a traceability object that has no scope, requirement nor document."""
    try:
        await svc.delete(db, test_object_id)
    except svc.TestObjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Test object non trovato") from exc
    except svc.TestObjectInUseError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "test_object_in_use",
                "message": "L'oggetto ha ambiti, requisiti o documenti: scollegali prima",
            },
        ) from exc
