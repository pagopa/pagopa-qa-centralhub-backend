"""Run lifecycle of the APIM map jobs: one run per kind at a time (DESIGN-apim.md §12)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ea_apim import EaApimRun
from app.models.feature_visibility import FeatureVisibility
from app.services.ea.apim.config import CODE_LOCK_ID, FEATURE_KEY, LIVE_LOCK_ID

logger = structlog.get_logger(__name__)

STALE_AFTER = timedelta(hours=2)
_LOCKS = {"code": CODE_LOCK_ID, "live": LIVE_LOCK_ID}


class ApimRunBusyError(RuntimeError):
    """A run of the same kind is already in progress."""


def now() -> datetime:
    return datetime.now(UTC)


async def feature_enabled(db: AsyncSession) -> bool:
    """The ``ea_apim`` feature is off unless someone switched it on (DEFAULT_DISABLED_FEATURES)."""
    try:
        row = await db.get(FeatureVisibility, FEATURE_KEY)
        return bool(row and row.enabled)
    except Exception:
        logger.exception("ea_apim feature_enabled failed")
        raise


async def running_run(db: AsyncSession, kind: str) -> EaApimRun | None:
    try:
        run: EaApimRun | None = await db.scalar(
            select(EaApimRun)
            .where(
                EaApimRun.kind == kind,
                EaApimRun.status == "running",
                EaApimRun.started_at > now() - STALE_AFTER,
            )
            .order_by(EaApimRun.started_at.desc())
            .limit(1)
        )
        return run
    except Exception:
        logger.exception("ea_apim running_run failed", kind=kind)
        raise


async def create_run(db: AsyncSession, *, kind: str, trigger: str, actor: str | None) -> EaApimRun:
    """Register a run, refusing if one of the same kind is in progress (stale ones are closed)."""
    try:
        await db.execute(select(func.pg_advisory_xact_lock(_LOCKS[kind])))
        if await running_run(db, kind) is not None:
            await db.rollback()
            raise ApimRunBusyError("Un aggiornamento della mappa APIM è già in corso")
        t = now()
        for stale in await db.scalars(
            select(EaApimRun).where(EaApimRun.kind == kind, EaApimRun.status == "running")
        ):
            stale.status = "failed"
            stale.finished_at = t
            stale.error = "Interrotta: nessun avanzamento per più di due ore"
        run = EaApimRun(
            kind=kind, trigger=trigger, triggered_by=actor, status="running", started_at=t
        )
        db.add(run)
        await db.commit()
        await db.refresh(run)
        return run
    except ApimRunBusyError:
        raise
    except Exception:
        logger.exception("ea_apim create_run failed", kind=kind)
        raise


async def finish_run(
    db: AsyncSession, run_id: uuid.UUID, *, status: str, stats: dict[str, Any], error: str | None
) -> None:
    try:
        run = await db.get(EaApimRun, run_id)
        if run is None:
            logger.warning("ea_apim finish_run: run not found", run_id=str(run_id))
            return
        run.status = status
        run.stats = stats
        run.error = error
        run.finished_at = now()
        await db.commit()
    except Exception:
        logger.exception("ea_apim finish_run failed", run_id=str(run_id))
        raise
