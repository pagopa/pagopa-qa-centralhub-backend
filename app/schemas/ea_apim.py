from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel


class ApimRunOut(BaseModel):
    id: str
    kind: str
    trigger: str
    triggered_by: str | None = None
    started_at: datetime
    finished_at: datetime | None = None
    status: str
    stats: dict[str, Any]
    error: str | None = None


class ApimViewOut(BaseModel):
    """Merged view of one environment; items keep the shape documented in
    docs/ea-map/DESIGN-apim.md (APIs, products and services with sources and differences)."""

    apis: list[dict[str, Any]]
    products: dict[str, dict[str, Any]]
    services: dict[str, dict[str, Any]]
    live: dict[str, Any]
    meta: dict[str, Any]


class ApimComponentApi(BaseModel):
    env: str
    id: str
    title: str | None = None
    path: str | None = None
    ver: str | None = None
    products: list[str]
    srcs: list[str]
    diff: list[str]
    defined_here: bool


class ApimSyncRequest(BaseModel):
    kind: Literal["code", "live"] = "code"
    actor: str | None = None


class ApimRunsOut(BaseModel):
    code: ApimRunOut | None = None
    live: ApimRunOut | None = None
    live_enabled: bool
