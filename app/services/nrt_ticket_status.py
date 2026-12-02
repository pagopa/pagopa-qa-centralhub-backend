"""Refresh of the Jira status stored on the tickets linked to listed test runs."""

from __future__ import annotations

import re
from typing import Any, Protocol, cast

import httpx
import structlog
from sqlalchemy import CursorResult, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_metrics import TestRun
from app.services.test_metrics import _list_window_start

logger = structlog.get_logger(__name__)

_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
CHUNK_SIZE = 50


class JiraLookup(Protocol):
    async def get_issues_by_jql(self, jql: str) -> list[dict[str, Any]]: ...


def normalize_issue_key(value: str | None) -> str | None:
    """Upper-case Jira key, or None when the stored text is not a valid key."""
    if not value:
        return None
    key = value.strip().upper()
    return key if _KEY_RE.match(key) else None


def _status_name(issue: dict[str, Any]) -> str | None:
    name = (issue.get("fields") or {}).get("status", {}).get("name")
    return name if isinstance(name, str) and name else None


def _collect(issues: list[dict[str, Any]]) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for issue in issues:
        key = normalize_issue_key(issue.get("key"))
        name = _status_name(issue)
        if key and name:
            statuses[key] = name
    return statuses


async def _fetch_chunk(client: JiraLookup, keys: list[str]) -> dict[str, str]:
    try:
        issues = await client.get_issues_by_jql(f"key in ({', '.join(keys)})")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 400:
            raise
        # A key of a missing or forbidden project fails the whole JQL: split to isolate it.
        if len(keys) == 1:
            logger.warning("nrt_ticket_status_key_skipped", key=keys[0])
            return {}
        middle = len(keys) // 2
        left = await _fetch_chunk(client, keys[:middle])
        right = await _fetch_chunk(client, keys[middle:])
        return {**left, **right}
    return _collect(issues)


async def _fetch_statuses(client: JiraLookup, keys: list[str]) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for start in range(0, len(keys), CHUNK_SIZE):
        statuses.update(await _fetch_chunk(client, keys[start : start + CHUNK_SIZE]))
    return statuses


async def refresh_ticket_statuses(db: AsyncSession, client: JiraLookup) -> dict[str, int]:
    """Align the stored ticket statuses of the runs of the list window with Jira.

    Returns how many distinct valid keys were looked up and how many status values were written.
    Keys Jira does not return keep their stored status.
    """
    rows = (
        await db.execute(
            select(
                TestRun.id,
                TestRun.product_issue,
                TestRun.qa_issue,
                TestRun.product_issue_status,
                TestRun.qa_issue_status,
            )
            .where(TestRun.timestamp_end > _list_window_start())
            .where(or_(TestRun.product_issue.is_not(None), TestRun.qa_issue.is_not(None)))
        )
    ).all()

    candidates = {
        normalize_issue_key(value) for row in rows for value in (row.product_issue, row.qa_issue)
    }
    keys = sorted(key for key in candidates if key)
    # Do not hold a transaction open while waiting for Jira.
    await db.rollback()
    if not keys:
        return {"checked": 0, "updated": 0}

    statuses = await _fetch_statuses(client, keys)

    written = 0
    for row in rows:
        # Each update is guarded by the ticket read earlier: a ticket the user changed while
        # Jira was being queried must not receive the status of the previous one.
        for issue, current, column in (
            (row.product_issue, row.product_issue_status, "product_issue_status"),
            (row.qa_issue, row.qa_issue_status, "qa_issue_status"),
        ):
            status = statuses.get(normalize_issue_key(issue) or "")
            if not status or status == current:
                continue
            is_product = column == "product_issue_status"
            issue_column = TestRun.product_issue if is_product else TestRun.qa_issue
            result = cast(
                "CursorResult[Any]",
                await db.execute(
                    update(TestRun)
                    .where(TestRun.id == row.id, issue_column == issue)
                    .values({column: status})
                ),
            )
            written += result.rowcount or 0
    if written:
        await db.commit()
    logger.info("nrt_ticket_status_refreshed", checked=len(keys), updated=written)
    return {"checked": len(keys), "updated": written}
