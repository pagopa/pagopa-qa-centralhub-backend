from __future__ import annotations

# ruff: noqa: S101
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import settings
from app.tasks import celery_app, schedule  # noqa: F401  (loads the beat schedule)
from app.tasks import sync_nrt_ticket_status as task_module


def _configure_jira(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "jira_base_url", "https://jira.test")
    monkeypatch.setattr(settings, "jira_email", "qa@test.it")
    monkeypatch.setattr(settings, "jira_api_token", "token")


@pytest.fixture
def fake_session(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    session = MagicMock()
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=session)
    context.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr("app.core.db.async_session", MagicMock(return_value=context))
    return session


async def test_task_refreshes_statuses(
    monkeypatch: pytest.MonkeyPatch, fake_session: MagicMock
) -> None:
    _configure_jira(monkeypatch)
    refresh = AsyncMock(return_value={"checked": 3, "updated": 2})
    monkeypatch.setattr("app.services.nrt_ticket_status.refresh_ticket_statuses", refresh)

    result = await task_module._async_refresh()

    refresh.assert_awaited_once()
    assert refresh.await_args.args[0] is fake_session
    assert result == {"status": "ok", "checked": 3, "updated": 2}


async def test_task_skips_when_jira_is_not_configured(
    monkeypatch: pytest.MonkeyPatch, fake_session: MagicMock
) -> None:
    monkeypatch.setattr(settings, "jira_base_url", "")
    refresh = AsyncMock()
    monkeypatch.setattr("app.services.nrt_ticket_status.refresh_ticket_statuses", refresh)

    assert await task_module._async_refresh() == {"status": "not_configured"}
    refresh.assert_not_awaited()


async def test_task_reports_unexpected_errors(
    monkeypatch: pytest.MonkeyPatch, fake_session: MagicMock
) -> None:
    _configure_jira(monkeypatch)
    monkeypatch.setattr(
        "app.services.nrt_ticket_status.refresh_ticket_statuses",
        AsyncMock(side_effect=RuntimeError("boom")),
    )

    assert await task_module._async_refresh() == {"status": "error"}


def test_beat_runs_the_refresh_every_30_minutes() -> None:
    entry = celery_app.conf.beat_schedule["refresh-nrt-ticket-status"]
    assert entry["task"] == "app.tasks.sync_nrt_ticket_status.refresh_nrt_ticket_status"
    assert entry["schedule"] == settings.nrt_ticket_refresh_interval_s == 1800.0
    assert entry["options"] == {"expires": 1800.0}
