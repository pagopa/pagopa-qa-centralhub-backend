from __future__ import annotations

# ruff: noqa: S101
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from httpx import AsyncClient

from app.config import settings
from app.services import nrt_ticket_status as svc

URL = "/api/v1/test-metrics/nrts/ticket-status/refresh"


async def test_refresh_returns_the_counts(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "jira_base_url", "https://jira.test")
    monkeypatch.setattr(settings, "jira_email", "qa@test.it")
    monkeypatch.setattr(settings, "jira_api_token", "token")
    mock = AsyncMock(return_value={"checked": 4, "updated": 1})
    with patch.object(svc, "refresh_ticket_statuses", mock):
        response = await client.post(URL)
    assert response.status_code == 200, response.text
    assert response.json() == {"checked": 4, "updated": 1}


async def test_refresh_answers_503_when_jira_is_not_configured(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "jira_api_token", "")
    mock = AsyncMock()
    with patch.object(svc, "refresh_ticket_statuses", mock):
        response = await client.post(URL)
    assert response.status_code == 503
    assert response.json()["detail"] == "Jira not configured"
    mock.assert_not_awaited()


async def test_refresh_answers_502_when_jira_cannot_be_reached(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "jira_base_url", "https://jira.test")
    monkeypatch.setattr(settings, "jira_email", "qa@test.it")
    monkeypatch.setattr(settings, "jira_api_token", "token")
    mock = AsyncMock(side_effect=httpx.ConnectError("down"))
    with patch.object(svc, "refresh_ticket_statuses", mock):
        response = await client.post(URL)
    assert response.status_code == 502
