"""pagoPA in numeri: reads the daily JSON files written to Blob Storage and serves them merged.

Per domain (e.g. ``biz_event``) a job writes two blobs:

* queries (optional): ``{"queries": [{"query-data-id": "...", "sql": "..."}]}``
* data:    ``{"queries": [{"query-data-id": "...", "valori": [{...}, ...]}]}``

Some domains (``PBTN_YEARLY_DOMAINS``, e.g. ``fatturazione``) are written once per year in their
own folder (``Fatturazione_2026/fatturazione_results_2026.json``): the snapshot carries the latest
year found, and :func:`get_domain_year` serves any earlier one.

They are joined on ``query-data-id``, the key the frontend uses to place each value. The merged
snapshot is cached for ``pbtn_cache_ttl_s``; when a domain cannot be read, its last good copy is
served and marked stale. The SAS token is only ever placed in the request URL: errors and logs
name the blob, never the URL.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import structlog

from app.config import settings

logger = structlog.get_logger(__name__)

QUERY_DATA_ID_RE = re.compile(r"^[a-z0-9_]{1,128}$")
DOMAIN_RE = re.compile(r"^[a-z0-9_-]{1,64}$")

# Tests replace this with an httpx.MockTransport.
_transport: httpx.AsyncBaseTransport | None = None


class PbtnNotConfiguredError(RuntimeError):
    """The SAS token or the domain list is missing."""


class PbtnUnknownYearError(LookupError):
    """The domain is not read per year, or the year is outside the configured range."""


class PbtnSourceError(RuntimeError):
    """A blob could not be read or parsed. The message never contains the URL."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class Dataset:
    query_data_id: str
    domain: str
    sql: str | None
    rows: list[dict[str, Any]]
    has_data: bool


@dataclass
class DomainStatus:
    domain: str
    ok: bool
    stale: bool
    data_updated_at: datetime | None
    error: str | None = None
    # The data file is not in the container yet (HTTP 404): expected while the job is rolled out.
    missing: bool = False
    # Year of the file read, for the domains written once per year.
    year: int | None = None


@dataclass
class Snapshot:
    fetched_at: datetime
    domains: list[DomainStatus]
    datasets: dict[str, Dataset] = field(default_factory=dict)
    # Years with a data file, newest first, for the domains written once per year.
    years: dict[str, list[int]] = field(default_factory=dict)


@dataclass
class _DomainResult:
    status: DomainStatus
    datasets: dict[str, Dataset]
    years: list[int] = field(default_factory=list)


_cache: Snapshot | None = None
_cache_expires_at: float = 0.0
_domain_cache: dict[str, _DomainResult] = {}
_year_cache: dict[tuple[str, int], tuple[float, Snapshot]] = {}
_lock = asyncio.Lock()


def reset_cache() -> None:
    global _cache, _cache_expires_at
    _cache = None
    _cache_expires_at = 0.0
    _domain_cache.clear()
    _year_cache.clear()


def _current_year() -> int:
    return datetime.now(UTC).year


def _yearly_blobs(domain: str, year: int) -> tuple[str, str]:
    """(queries blob, data blob) of a domain written once per year."""
    names = {"Domain": domain[:1].upper() + domain[1:], "domain": domain, "year": year}
    return (
        settings.pbtn_yearly_queries_blob_pattern.format(**names),
        settings.pbtn_yearly_data_blob_pattern.format(**names),
    )


def _blob_path(blob_name: str) -> str:
    """Path of the blob inside the container (prefix included): safe to log."""
    prefix = settings.pbtn_blob_prefix.strip("/")
    return f"{prefix}/{blob_name}" if prefix else blob_name


def _blob_url(blob_name: str) -> str:
    base = settings.pbtn_blob_account_url.rstrip("/")
    container = quote(settings.pbtn_blob_container, safe="")
    sas = settings.pbtn_blob_sas_token.lstrip("?")
    return f"{base}/{container}/{quote(_blob_path(blob_name), safe='/')}?{sas}"


def _sas_summary() -> dict[str, str | None]:
    """The SAS fields that help diagnose a 403/404, never the signature (``sig``)."""
    fields = parse_qs(settings.pbtn_blob_sas_token.lstrip("?"))

    def first(key: str) -> str | None:
        values = fields.get(key)
        return values[0] if values else None

    return {
        "sas_resource": first("sr"),
        "sas_permissions": first("sp"),
        "sas_start": first("st"),
        "sas_expiry": first("se"),
        "sas_has_signature": "yes" if first("sig") else "no",
    }


def _log_config(domains: list[str]) -> None:
    """Logged at every reload, so the pod logs show what the backend is really reading."""
    if settings.pbtn_local_dir:
        logger.info("pbtn_config", source="local_dir", local_dir=settings.pbtn_local_dir)
    else:
        logger.info(
            "pbtn_config",
            source="blob",
            account_host=urlsplit(settings.pbtn_blob_account_url).hostname,
            container=settings.pbtn_blob_container,
            prefix=settings.pbtn_blob_prefix,
            data_blob_pattern=settings.pbtn_data_blob_pattern,
            queries_blob_pattern=settings.pbtn_queries_blob_pattern,
            sas_set=bool(settings.pbtn_blob_sas_token),
            **_sas_summary(),
        )
    logger.info(
        "pbtn_domains",
        domains=domains,
        yearly_domains=settings.pbtn_yearly_domain_list,
        yearly_data_blob_pattern=settings.pbtn_yearly_data_blob_pattern,
        cache_ttl_s=settings.pbtn_cache_ttl_s,
    )


def _read_local(blob_name: str) -> tuple[Any, datetime | None]:
    """Development only (PBTN_LOCAL_DIR): reads the file from a local folder."""
    path = Path(settings.pbtn_local_dir) / blob_name
    if not path.is_file():
        raise PbtnSourceError(f"{blob_name}: HTTP 404", 404)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise PbtnSourceError(f"{blob_name}: invalid JSON") from None
    return payload, datetime.fromtimestamp(path.stat().st_mtime, UTC)


async def _fetch_blob(client: httpx.AsyncClient, blob_name: str) -> tuple[Any, datetime | None]:
    if settings.pbtn_local_dir:
        return _read_local(blob_name)
    path = _blob_path(blob_name)
    started = time.monotonic()
    try:
        response = await client.get(_blob_url(blob_name))
    except httpx.HTTPError as exc:
        # str(exc) may contain the URL: report only the error type.
        logger.warning("pbtn_blob_request_failed", blob=path, error=type(exc).__name__)
        raise PbtnSourceError(f"{path}: {type(exc).__name__}") from None
    # Azure explains every failure in x-ms-error-code (BlobNotFound, ContainerNotFound,
    # AuthenticationFailed, AuthorizationFailure, ...): log it with the request id.
    error_code = response.headers.get("x-ms-error-code")
    log = logger.info if response.status_code == 200 else logger.warning
    log(
        "pbtn_blob_fetch",
        blob=path,
        status=response.status_code,
        error_code=error_code,
        request_id=response.headers.get("x-ms-request-id"),
        last_modified=response.headers.get("last-modified"),
        content_length=response.headers.get("content-length"),
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )
    if response.status_code != 200:
        detail = f" {error_code}" if error_code else ""
        raise PbtnSourceError(f"{path}: HTTP {response.status_code}{detail}", response.status_code)
    try:
        payload = response.json()
    except ValueError:
        raise PbtnSourceError(f"{blob_name}: invalid JSON") from None
    last_modified = None
    header = response.headers.get("last-modified")
    if header:
        try:
            last_modified = parsedate_to_datetime(header).astimezone(UTC)
        except (TypeError, ValueError):
            last_modified = None
    return payload, last_modified


async def _blob_exists(client: httpx.AsyncClient, blob_name: str) -> bool:
    """HEAD of the blob: tells which years have a file without downloading it."""
    if settings.pbtn_local_dir:
        return (Path(settings.pbtn_local_dir) / blob_name).is_file()
    path = _blob_path(blob_name)
    try:
        response = await client.head(_blob_url(blob_name))
    except httpx.HTTPError as exc:
        logger.warning("pbtn_blob_request_failed", blob=path, error=type(exc).__name__)
        raise PbtnSourceError(f"{path}: {type(exc).__name__}") from None
    if response.status_code == 404:
        return False
    if response.status_code != 200:
        error_code = response.headers.get("x-ms-error-code")
        logger.warning(
            "pbtn_blob_head", blob=path, status=response.status_code, error_code=error_code
        )
        detail = f" {error_code}" if error_code else ""
        raise PbtnSourceError(f"{path}: HTTP {response.status_code}{detail}", response.status_code)
    return True


async def _available_years(client: httpx.AsyncClient, domain: str) -> list[int]:
    """Years from the current one back to PBTN_YEARLY_FIRST_YEAR that have a data file."""
    years = list(range(_current_year(), settings.pbtn_yearly_first_year - 1, -1))
    found = await asyncio.gather(
        *(_blob_exists(client, _yearly_blobs(domain, y)[1]) for y in years)
    )
    return [year for year, exists in zip(years, found, strict=True) if exists]


def _entries(payload: Any, blob_name: str) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("queries"), list):
        raise PbtnSourceError(f"{blob_name}: missing 'queries' list")
    valid: list[dict[str, Any]] = []
    for entry in payload["queries"]:
        qid = entry.get("query-data-id") if isinstance(entry, dict) else None
        if not isinstance(qid, str) or not QUERY_DATA_ID_RE.match(qid):
            logger.warning("pbtn_entry_skipped", blob=blob_name, reason="invalid query-data-id")
            continue
        valid.append(entry)
    return valid


def merge_domain(
    domain: str, queries_payload: Any, data_payload: Any, queries_blob: str, data_blob: str
) -> dict[str, Dataset]:
    """Joins the two files of a domain on query-data-id."""
    datasets: dict[str, Dataset] = {}
    for entry in _entries(queries_payload, queries_blob):
        sql = entry.get("sql")
        datasets[entry["query-data-id"]] = Dataset(
            query_data_id=entry["query-data-id"],
            domain=domain,
            sql=sql if isinstance(sql, str) else None,
            rows=[],
            has_data=False,
        )
    for entry in _entries(data_payload, data_blob):
        qid = entry["query-data-id"]
        rows = entry.get("valori")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            logger.warning("pbtn_entry_skipped", blob=data_blob, query_data_id=qid, reason="valori")
            continue
        dataset = datasets.get(qid)
        if dataset is None:
            dataset = Dataset(query_data_id=qid, domain=domain, sql=None, rows=[], has_data=False)
            datasets[qid] = dataset
        dataset.rows = rows
        dataset.has_data = True
    return datasets


async def _fetch_queries(client: httpx.AsyncClient, blob_name: str) -> Any:
    """The queries file only adds the SQL: when it is missing the domain is still served."""
    try:
        payload, _ = await _fetch_blob(client, blob_name)
    except PbtnSourceError as exc:
        if exc.status_code != 404:
            raise
        logger.info("pbtn_queries_blob_missing", blob=blob_name)
        return {"queries": []}
    return payload


async def _fetch_yearly_queries(client: httpx.AsyncClient, domain: str, year: int) -> Any:
    """The year folder first, then the prefix root (where the job used to write it)."""
    payload = await _fetch_queries(client, _yearly_blobs(domain, year)[0])
    if isinstance(payload, dict) and payload.get("queries"):
        return payload
    return await _fetch_queries(client, settings.pbtn_queries_blob_pattern.format(domain=domain))


async def _load_domain(
    client: httpx.AsyncClient, domain: str, year: int | None = None
) -> _DomainResult:
    if domain not in settings.pbtn_yearly_domain_list:
        queries_blob = settings.pbtn_queries_blob_pattern.format(domain=domain)
        data_blob = settings.pbtn_data_blob_pattern.format(domain=domain)
        queries_payload, (data_payload, data_updated_at) = await asyncio.gather(
            _fetch_queries(client, queries_blob), _fetch_blob(client, data_blob)
        )
        datasets = merge_domain(domain, queries_payload, data_payload, queries_blob, data_blob)
        status = DomainStatus(domain=domain, ok=True, stale=False, data_updated_at=data_updated_at)
        return _DomainResult(status=status, datasets=datasets)

    years = await _available_years(client, domain)
    if year is None:
        if not years:
            missing_blob = _blob_path(_yearly_blobs(domain, _current_year())[1])
            raise PbtnSourceError(f"{missing_blob}: HTTP 404", 404)
        year = years[0]
    queries_blob, data_blob = _yearly_blobs(domain, year)
    queries_payload, (data_payload, data_updated_at) = await asyncio.gather(
        _fetch_yearly_queries(client, domain, year), _fetch_blob(client, data_blob)
    )
    datasets = merge_domain(domain, queries_payload, data_payload, queries_blob, data_blob)
    status = DomainStatus(
        domain=domain, ok=True, stale=False, data_updated_at=data_updated_at, year=year
    )
    return _DomainResult(status=status, datasets=datasets, years=years)


async def _build_snapshot() -> Snapshot:
    domains = settings.pbtn_domain_list
    if not (settings.pbtn_blob_sas_token or settings.pbtn_local_dir) or not domains:
        raise PbtnNotConfiguredError("pagoPA in numeri: PBTN_BLOB_SAS_TOKEN or PBTN_DOMAINS unset")
    for domain in domains:
        if not DOMAIN_RE.match(domain):
            raise PbtnNotConfiguredError(f"pagoPA in numeri: invalid domain {domain!r}")
    _log_config(domains)

    async with httpx.AsyncClient(
        timeout=settings.pbtn_http_timeout_s, transport=_transport
    ) as client:
        results = await asyncio.gather(
            *(_load_domain(client, d) for d in domains), return_exceptions=True
        )

    statuses: list[DomainStatus] = []
    datasets: dict[str, Dataset] = {}
    years: dict[str, list[int]] = {}
    for domain, result in zip(domains, results, strict=True):
        if isinstance(result, _DomainResult):
            _domain_cache[domain] = result
            current = result
        else:
            error = str(result) if isinstance(result, PbtnSourceError) else type(result).__name__
            logger.warning("pbtn_domain_failed", domain=domain, error=error)
            previous = _domain_cache.get(domain)
            if previous is None:
                missing = isinstance(result, PbtnSourceError) and result.status_code == 404
                statuses.append(
                    DomainStatus(
                        domain,
                        ok=False,
                        stale=False,
                        data_updated_at=None,
                        error=error,
                        missing=missing,
                    )
                )
                continue
            current = _DomainResult(
                status=DomainStatus(
                    domain,
                    ok=False,
                    stale=True,
                    data_updated_at=previous.status.data_updated_at,
                    error=error,
                    year=previous.status.year,
                ),
                datasets=previous.datasets,
                years=previous.years,
            )
        statuses.append(current.status)
        if current.status.year is not None:
            years[domain] = current.years
        for qid, dataset in current.datasets.items():
            if qid in datasets:
                # Some ids are written by two domains (panoramica repeats biz_event totals): the
                # first domain in PBTN_DOMAINS wins; warn only when the two copies disagree.
                if datasets[qid].rows != dataset.rows:
                    logger.warning("pbtn_duplicate_query_data_id", query_data_id=qid, domain=domain)
                continue
            datasets[qid] = dataset

    logger.info(
        "pbtn_snapshot_built",
        ok=[s.domain for s in statuses if s.ok],
        stale=[s.domain for s in statuses if s.stale],
        missing=[s.domain for s in statuses if s.missing],
        failed=[s.domain for s in statuses if not s.ok and not s.stale and not s.missing],
        datasets=len(datasets),
    )
    return Snapshot(fetched_at=datetime.now(UTC), domains=statuses, datasets=datasets, years=years)


async def get_snapshot(force: bool = False) -> Snapshot:
    """Returns the cached snapshot, reloading it when expired or when ``force`` is set."""
    global _cache, _cache_expires_at
    if not force and _cache is not None and time.monotonic() < _cache_expires_at:
        return _cache
    async with _lock:
        if not force and _cache is not None and time.monotonic() < _cache_expires_at:
            return _cache
        if force:
            _year_cache.clear()
        snapshot = await _build_snapshot()
        all_failed = not any(status.ok for status in snapshot.domains)
        _cache = snapshot
        # Retry soon when nothing could be read, instead of caching the failure for the full TTL.
        ttl = min(settings.pbtn_cache_ttl_s, 60.0) if all_failed else settings.pbtn_cache_ttl_s
        _cache_expires_at = time.monotonic() + ttl
        return snapshot


async def get_domain_year(domain: str, year: int) -> Snapshot:
    """One year of a domain written once per year, with the same shape as the full snapshot."""
    if not (settings.pbtn_blob_sas_token or settings.pbtn_local_dir):
        raise PbtnNotConfiguredError("pagoPA in numeri: PBTN_BLOB_SAS_TOKEN unset")
    if domain not in settings.pbtn_yearly_domain_list:
        raise PbtnUnknownYearError(f"{domain} is not read per year")
    if not settings.pbtn_yearly_first_year <= year <= _current_year():
        raise PbtnUnknownYearError(f"{domain}: year {year} out of range")
    key = (domain, year)
    cached = _year_cache.get(key)
    if cached is not None and time.monotonic() < cached[0]:
        return cached[1]

    async with httpx.AsyncClient(
        timeout=settings.pbtn_http_timeout_s, transport=_transport
    ) as client:
        try:
            result = await _load_domain(client, domain, year)
        except PbtnSourceError as exc:
            logger.warning("pbtn_domain_year_failed", domain=domain, year=year, error=str(exc))
            status = DomainStatus(
                domain,
                ok=False,
                stale=False,
                data_updated_at=None,
                error=str(exc),
                missing=exc.status_code == 404,
                year=year,
            )
            snapshot = Snapshot(fetched_at=datetime.now(UTC), domains=[status])
            _year_cache[key] = (time.monotonic() + min(settings.pbtn_cache_ttl_s, 60.0), snapshot)
            return snapshot

    snapshot = Snapshot(
        fetched_at=datetime.now(UTC),
        domains=[result.status],
        datasets=result.datasets,
        years={domain: result.years},
    )
    _year_cache[key] = (time.monotonic() + settings.pbtn_cache_ttl_s, snapshot)
    return snapshot
