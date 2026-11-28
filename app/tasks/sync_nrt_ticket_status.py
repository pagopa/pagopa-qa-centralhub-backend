"""Periodic refresh of the Jira status of the tickets linked to listed test runs."""

from __future__ import annotations

from typing import Any

import structlog

from app.tasks import celery_app
from app.tasks.async_runner import run_async_task

logger = structlog.get_logger(__name__)


@celery_app.task(name="app.tasks.sync_nrt_ticket_status.refresh_nrt_ticket_status")  # type: ignore[untyped-decorator]
def refresh_nrt_ticket_status() -> dict[str, Any]:
    return run_async_task(_async_refresh())


async def _async_refresh() -> dict[str, Any]:
    from app.config import settings
    from app.core.db import async_session
    from app.services.jira import JiraClient
    from app.services.nrt_ticket_status import refresh_ticket_statuses

    if not (settings.jira_base_url and settings.jira_email and settings.jira_api_token):
        logger.info("nrt_ticket_status_refresh_skipped", reason="jira_not_configured")
        return {"status": "not_configured"}
    try:
        async with async_session() as db:
            result = await refresh_ticket_statuses(db, JiraClient())
    except Exception:
        logger.exception("nrt_ticket_status_refresh_failed")
        return {"status": "error"}
    return {"status": "ok", **result}
