"""APIM map of the EA Map (docs/ea-map/DESIGN-apim.md §12). Every endpoint answers 404 while the
``ea_apim`` feature is off, so the existing EA Map is unchanged until someone switches it on."""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, status

from app.config import settings
from app.deps import DbDep
from app.schemas.ea_apim import (
    ApimComponentApi,
    ApimRunOut,
    ApimRunsOut,
    ApimSyncRequest,
    ApimViewOut,
)
from app.services.ea.apim import runs as runs_svc
from app.services.ea.apim import view as view_svc

router = APIRouter()
logger = structlog.get_logger(__name__)


async def _require_feature(db: DbDep) -> None:
    if not await runs_svc.feature_enabled(db):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Funzione non attiva")


@router.get("", response_model=ApimViewOut)
async def get_apim(
    db: DbDep, env: str = Query(default="prod", pattern="^(dev|uat|prod)$")
) -> ApimViewOut:
    await _require_feature(db)
    return ApimViewOut(**await view_svc.apim_view(db, env))


@router.get("/components/{node_id}", response_model=list[ApimComponentApi])
async def get_component_apis(node_id: str, db: DbDep) -> list[ApimComponentApi]:
    await _require_feature(db)
    return [ApimComponentApi(**x) for x in await view_svc.component_apis(db, node_id)]


@router.get("/runs", response_model=ApimRunsOut)
async def get_runs(db: DbDep) -> ApimRunsOut:
    await _require_feature(db)
    last: dict[str, Any] = await view_svc.last_runs(db)
    return ApimRunsOut(
        code=ApimRunOut(**last["code"]) if last["code"] else None,
        live=ApimRunOut(**last["live"]) if last["live"] else None,
        live_enabled=settings.ea_apim_live_enabled,
    )


def _dispatch(kind: str, run_id: str, background: BackgroundTasks) -> None:
    """Hand the run to the Celery worker; without a broker (local dev) run it in-process."""
    try:
        from app.tasks.sync_ea_apim import sync_ea_apim_code, sync_ea_apim_live

        task = sync_ea_apim_code if kind == "code" else sync_ea_apim_live
        task.apply_async(args=[run_id], retry=False)
        logger.info("ea_apim_run_dispatched", kind=kind, run_id=run_id)
    except Exception:  # noqa: BLE001 - broker down: still let the user run it
        logger.warning("ea_apim_run_dispatch_inprocess", kind=kind, run_id=run_id)
        import uuid

        from app.tasks.sync_ea_apim import run_registered

        background.add_task(run_registered, kind, uuid.UUID(run_id))


@router.post("/sync", response_model=ApimRunOut, status_code=status.HTTP_202_ACCEPTED)
async def trigger_sync(body: ApimSyncRequest, db: DbDep, background: BackgroundTasks) -> ApimRunOut:
    await _require_feature(db)
    if body.kind == "live" and not settings.ea_apim_live_enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="La lettura live degli APIM non è attiva su questa istanza",
        )
    try:
        run = await runs_svc.create_run(db, kind=body.kind, trigger="manual", actor=body.actor)
    except runs_svc.ApimRunBusyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    _dispatch(body.kind, str(run.id), background)
    out = view_svc.run_out(run)
    assert out is not None  # noqa: S101
    return ApimRunOut(**out)
