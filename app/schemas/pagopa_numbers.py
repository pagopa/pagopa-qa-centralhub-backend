from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class PbtnDatasetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    query_data_id: str
    domain: str
    sql: str | None
    rows: list[dict[str, Any]]
    has_data: bool


class PbtnDomainStatusOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    domain: str
    ok: bool
    stale: bool
    data_updated_at: datetime | None
    error: str | None
    missing: bool = False
    year: int | None = None


class PbtnSnapshotOut(BaseModel):
    fetched_at: datetime
    domains: list[PbtnDomainStatusOut]
    datasets: dict[str, PbtnDatasetOut]
    # Years with a data file, newest first, for the domains written once per year.
    years: dict[str, list[int]] = {}
