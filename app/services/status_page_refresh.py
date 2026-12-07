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
    result = await _read_and_apply(db, application_ids)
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


async def _sync_idle(db: AsyncSession) -> bool:
    """True when no full sync runs or waits to run; then holds the sync lock for this transaction.

    A pending sync holds SYNC_PENDING_LOCK_ID: probing it in shared mode fails, and on success
    the probe is released at once (CASE evaluates in order) so it never delays the sync.
    """
    probe = text(
        "SELECT CASE WHEN pg_try_advisory_lock_shared(:pending) "
        "THEN pg_advisory_unlock_shared(:pending) ELSE false END"
    )
    if not await db.scalar(probe, {"pending": sync.SYNC_PENDING_LOCK_ID}):
        return False
    return bool(await db.scalar(select(func.pg_try_advisory_xact_lock_shared(sync.SYNC_LOCK_ID))))


async def _read_and_apply(db: AsyncSession, application_ids: set[uuid.UUID]) -> RefreshResult:
    """Read and store the applications not read recently, under a row lock on each of them.

    The sync lock is taken in shared mode for this transaction only, on the session's own
    connection, so a refresh holds one pooled connection and the lock goes with the commit.
    """
    if not await _sync_idle(db):
        await db.rollback()
        raise sync.StatusPageSyncInProgressError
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
