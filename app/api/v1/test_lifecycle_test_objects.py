"""Test objects (components under test) the Test Lifecycle scopes are linked to."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException

from app.deps import DbDep
from app.schemas.test_lifecycle import TlTestObjectOut, TlTestObjectPatch
from app.services.test_lifecycle import test_objects as svc

router = APIRouter()


@router.get("/test-objects", response_model=list[TlTestObjectOut])
async def list_test_objects(db: DbDep) -> list[TlTestObjectOut]:
    return await svc.list_candidates(db)


@router.patch("/test-objects/{test_object_id}", response_model=TlTestObjectOut)
async def patch_test_object(
    test_object_id: uuid.UUID, body: TlTestObjectPatch, db: DbDep
) -> TlTestObjectOut:
    try:
        return await svc.update(
            db, test_object_id, body.model_dump(include=body.model_fields_set)
        )
    except svc.TestObjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Test object non trovato") from exc
    except svc.TestObjectUnknownError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "test_object_unknown",
                "message": "Test object sconosciuto: scegline uno dall'elenco",
            },
        ) from exc
