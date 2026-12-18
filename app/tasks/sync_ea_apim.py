"""Celery tasks of the APIM map (docs/ea-map/DESIGN-apim.md §12): code weekly, live daily.

Both do nothing while the ``ea_apim`` feature is off; the live task also needs
``EA_APIM_LIVE_ENABLED`` (only the UAT instance reads the APIMs).
"""

from __future__ import annotations

import uuid
from time import monotonic
from typing import Any

import structlog

from app.tasks import celery_app
from app.tasks.async_runner import run_async_task

logger = structlog.get_logger(__name__)


@celery_app.task(name="app.tasks.sync_ea_apim.sync_ea_apim_code")  # type: ignore[untyped-decorator]
def sync_ea_apim_code(run_id: str | None = None) -> dict[str, Any]:
    return _run("code", run_id)


@celery_app.task(name="app.tasks.sync_ea_apim.sync_ea_apim_live")  # type: ignore[untyped-decorator]
def sync_ea_apim_live(run_id: str | None = None) -> dict[str, Any]:
    return _run("live", run_id)


def _run(kind: str, run_id: str | None) -> dict[str, Any]:
    started = monotonic()
    log = logger.bind(kind=kind, run_id=run_id)
    log.info("ea_apim_task_started")
    try:
        result = run_async_task(execute(kind, run_id, trigger="beat"))
    except Exception:
        log.exception("ea_apim_task_failed", duration_ms=round((monotonic() - started) * 1000))
        raise
    log.info(
        "ea_apim_task_completed",
        status=result.get("status"),
        duration_ms=round((monotonic() - started) * 1000),
    )
    return result


async def execute(
    kind: str, run_id: str | None, *, trigger: str, actor: str | None = None
) -> dict[str, Any]:
    """Run a registered run, or (beat) register one first; skip when switched off or busy."""
    from app.config import settings
    from app.core.db import async_session
    from app.services.ea.apim import runs

    if run_id is None:
        async with async_session() as db:
            if not await runs.feature_enabled(db):
                return {"status": "skipped", "reason": "feature ea_apim disattivata"}
            if kind == "live" and not settings.ea_apim_live_enabled:
                return {"status": "skipped", "reason": "lettura live disattivata"}
            try:
                run = await runs.create_run(db, kind=kind, trigger=trigger, actor=actor)
            except runs.ApimRunBusyError:
                return {"status": "skipped", "reason": "già in corso"}
            run_id = str(run.id)
    return await run_registered(kind, uuid.UUID(run_id))


async def run_registered(kind: str, run_id: uuid.UUID) -> dict[str, Any]:
    from app.core.db import async_session

    if kind == "code":
        from app.services.ea.apim.collect import run_code
        from app.services.ea.apim.runs import finish_run
        from app.services.ea.sync.sources import SourceError, default_github

        try:
            github = default_github()
        except SourceError as exc:  # no token: close the run instead of leaving it running
            async with async_session() as db:
                await finish_run(db, run_id, status="failed", stats={}, error=str(exc))
            return {"run_id": str(run_id), "status": "failed", "error": str(exc)}
        try:
            return await run_code(run_id, github, async_session)
        finally:
            await github.aclose()
    from app.services.ea.apim.live import ArmApimReader, run_live

    reader = ArmApimReader()
    try:
        return await run_live(run_id, reader, async_session)
    finally:
        await reader.aclose()
