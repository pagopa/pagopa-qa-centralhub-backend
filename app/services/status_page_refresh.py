"""Targeted refresh of one status page application or product.

A refresh reads the versions of a few applications right away, with the same readers and the
same ``apply_reading`` as the full sync, so deploy events and history stay consistent. It holds
the sync lock in shared mode: refreshes run together, a full sync (exclusive) refuses them and
waits for them before starting. Each application row is locked while it is read and written, and
an application read less than ``REFRESH_COOLDOWN`` ago is not read again.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import structlog
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import engine as app_engine
from app.models.status_page import SpApplication, SpProduct, SpVersionState
from app.schemas.status_page import ApplicationRowOut
from app.services import status_page_sync as sync
from app.services.status_page import get_rows

logger = structlog.get_logger(__name__)

REFRESH_COOLDOWN = timedelta(seconds=30)


class RefreshNotFoundError(Exception):
    """The application or product does not exist, or the application is hidden."""


@dataclass
class RefreshResult:
    rows: list[ApplicationRowOut] = field(default_factory=list)
    read: int = 0
    skipped: int = 0
    events: int = 0


async def refresh_application(
    db: AsyncSession, application_id: uuid.UUID, *, requested_by: str
) -> RefreshResult:
    row = (
        await db.execute(
            select(SpApplication.hidden, SpProduct.hidden)
            .join(SpProduct)
            .where(SpApplication.id == application_id)
        )
    ).first()
    if row is None or row[0] or row[1]:
        raise RefreshNotFoundError(str(application_id))
    return await _refresh(db, {application_id}, requested_by=requested_by)


async def refresh_product(
    db: AsyncSession, product_id: uuid.UUID, *, requested_by: str
) -> RefreshResult:
    product = await db.get(SpProduct, product_id)
    if product is None:
        raise RefreshNotFoundError(str(product_id))
    if product.hidden:
        return RefreshResult()
    ids = set(
        await db.scalars(
            select(SpApplication.id).where(
                SpApplication.product_id == product_id, SpApplication.hidden.is_(False)
            )
        )
    )
    return await _refresh(db, ids, requested_by=requested_by)


async def _refresh(
    db: AsyncSession, application_ids: set[uuid.UUID], *, requested_by: str
) -> RefreshResult:
    if not application_ids:
        return RefreshResult()
    bind = db.bind
    lock_engine = bind if bind is not None and hasattr(bind, "connect") else app_engine
    async with lock_engine.connect() as lock_conn:
        acquired = bool(
            await lock_conn.scalar(select(func.pg_try_advisory_lock_shared(sync.SYNC_LOCK_ID)))
        )
        if not acquired:
            await db.rollback()
            raise sync.StatusPageSyncInProgressError
        try:
            result = await _read_and_apply(db, application_ids)
        finally:
            await lock_conn.execute(
                text("SELECT pg_advisory_unlock_shared(:id)"), {"id": sync.SYNC_LOCK_ID}
            )
            await lock_conn.commit()
    result.rows = await get_rows(db, application_ids)
    logger.info(
        "status_page_refresh",
        requested_by=requested_by,
        applications=[str(i) for i in sorted(application_ids)],
        read=result.read,
        skipped=result.skipped,
        events=result.events,
    )
    return result


async def _read_and_apply(db: AsyncSession, application_ids: set[uuid.UUID]) -> RefreshResult:
    """Read and store the applications not read recently, under a row lock on each of them."""
    try:
        applications = list(
            await db.scalars(
                select(SpApplication)
                .where(SpApplication.id.in_(application_ids))
                .order_by(SpApplication.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        repo_reads = await db.execute(
            select(SpVersionState.application_id, SpVersionState.checked_at).where(
                SpVersionState.application_id.in_(application_ids),
                SpVersionState.target == "REPO",
            )
        )
        checked: dict[uuid.UUID, datetime] = {app_id: at for app_id, at in repo_reads.all()}
        cutoff = sync._utcnow() - REFRESH_COOLDOWN
        due = [a for a in applications if checked.get(a.id) is None or checked[a.id] < cutoff]
        result = RefreshResult(read=len(due), skipped=len(applications) - len(due))
        if due:
            readings = await sync._read_all(due)
            outcome = await sync._apply_readings(db, due, readings, sync._utcnow())
            result.events = outcome.events
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        logger.exception("status_page_refresh failed")
        raise
