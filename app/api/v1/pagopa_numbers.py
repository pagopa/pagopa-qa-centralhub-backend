from __future__ import annotations

from fastapi import APIRouter, HTTPException, Path, Query, status

from app.schemas.pagopa_numbers import PbtnDatasetOut, PbtnDomainStatusOut, PbtnSnapshotOut
from app.services import pagopa_numbers as svc

router = APIRouter()


async def _snapshot(force: bool = False) -> svc.Snapshot:
    try:
        return await svc.get_snapshot(force=force)
    except svc.PbtnNotConfiguredError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="pagoPA in numeri non è configurato",
        ) from exc


def _to_out(snapshot: svc.Snapshot) -> PbtnSnapshotOut:
    return PbtnSnapshotOut(
        fetched_at=snapshot.fetched_at,
        domains=[PbtnDomainStatusOut.model_validate(d) for d in snapshot.domains],
        datasets={qid: PbtnDatasetOut.model_validate(ds) for qid, ds in snapshot.datasets.items()},
        years=snapshot.years,
    )


@router.get("", response_model=PbtnSnapshotOut)
async def get_pagopa_numbers() -> PbtnSnapshotOut:
    """All datasets, keyed by query-data-id, with the freshness of each domain."""
    return _to_out(await _snapshot())


@router.get("/domains/{domain}", response_model=PbtnSnapshotOut)
async def get_pagopa_numbers_domain_year(
    domain: str = Path(pattern=svc.DOMAIN_RE.pattern),
    year: int = Query(ge=2000, le=2100),
) -> PbtnSnapshotOut:
    """One year of a domain written once per year (e.g. fatturazione), shaped like the snapshot."""
    try:
        return _to_out(await svc.get_domain_year(domain, year))
    except svc.PbtnNotConfiguredError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="pagoPA in numeri non è configurato",
        ) from exc
    except svc.PbtnUnknownYearError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Anno non disponibile"
        ) from exc


@router.get("/datasets/{query_data_id}", response_model=PbtnDatasetOut)
async def get_pagopa_numbers_dataset(
    query_data_id: str = Path(pattern=svc.QUERY_DATA_ID_RE.pattern),
) -> PbtnDatasetOut:
    snapshot = await _snapshot()
    dataset = snapshot.datasets.get(query_data_id)
    if dataset is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset non trovato")
    return PbtnDatasetOut.model_validate(dataset)


@router.post("/refresh", response_model=PbtnSnapshotOut)
async def refresh_pagopa_numbers() -> PbtnSnapshotOut:
    """Reloads the files now, without waiting for the cache to expire."""
    return _to_out(await _snapshot(force=True))
