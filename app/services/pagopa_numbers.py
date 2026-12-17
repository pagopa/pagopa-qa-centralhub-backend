"""pagoPA in numeri: reads the daily JSON files written to Blob Storage and serves them merged.

Per domain (e.g. ``biz_event``) a job writes two blobs:

* queries (optional): ``{"queries": [{"query-data-id": "...", "sql": "..."}]}``
* data:    ``{"queries": [{"query-data-id": "...", "valori": [{...}, ...]}]}``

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


@dataclass
class Snapshot:
    fetched_at: datetime
    domains: list[DomainStatus]
    datasets: dict[str, Dataset] = field(default_factory=dict)


@dataclass
class _DomainResult:
    status: DomainStatus
    datasets: dict[str, Dataset]


_cache: Snapshot | None = None
_cache_expires_at: float = 0.0
_domain_cache: dict[str, _DomainResult] = {}
_lock = asyncio.Lock()


def reset_cache() -> None:
    global _cache, _cache_expires_at
    _cache = None
    _cache_expires_at = 0.0
    _domain_cache.clear()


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
    logger.info("pbtn_domains", domains=domains, cache_ttl_s=settings.pbtn_cache_ttl_s)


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


async def _load_domain(client: httpx.AsyncClient, domain: str) -> _DomainResult:
    queries_blob = settings.pbtn_queries_blob_pattern.format(domain=domain)
    data_blob = settings.pbtn_data_blob_pattern.format(domain=domain)
    queries_payload, (data_payload, data_updated_at) = await asyncio.gather(
        _fetch_queries(client, queries_blob), _fetch_blob(client, data_blob)
    )
    datasets = merge_domain(domain, queries_payload, data_payload, queries_blob, data_blob)
    status = DomainStatus(domain=domain, ok=True, stale=False, data_updated_at=data_updated_at)
    return _DomainResult(status=status, datasets=datasets)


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
                ),
                datasets=previous.datasets,
            )
        statuses.append(current.status)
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
    return Snapshot(fetched_at=datetime.now(UTC), domains=statuses, datasets=datasets)


async def get_snapshot(force: bool = False) -> Snapshot:
    """Returns the cached snapshot, reloading it when expired or when ``force`` is set."""
    global _cache, _cache_expires_at
    if not force and _cache is not None and time.monotonic() < _cache_expires_at:
        return _cache
    async with _lock:
        if not force and _cache is not None and time.monotonic() < _cache_expires_at:
            return _cache
        snapshot = await _build_snapshot()
        all_failed = not any(status.ok for status in snapshot.domains)
        _cache = snapshot
        # Retry soon when nothing could be read, instead of caching the failure for the full TTL.
        ttl = min(settings.pbtn_cache_ttl_s, 60.0) if all_failed else settings.pbtn_cache_ttl_s
        _cache_expires_at = time.monotonic() + ttl
        return snapshot
