from __future__ import annotations

# ruff: noqa: S101
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from app.config import settings
from app.core.features import DEFAULT_DISABLED_FEATURES, FEATURE_CATALOG
from app.core.permissions import ACTION_KEYS
from app.services import pagopa_numbers as svc

SAS = "sv=2024-01-01&sig=SECRET-SIGNATURE"

QUERIES = {
    "queries": [
        {"query-data-id": "totale_transato_mese_corrente", "sql": "SELECT 1"},
        {"query-data-id": "ticket_medio_mese_corrente", "sql": "SELECT 2"},
    ]
}
DATA = {
    "queries": [
        {"query-data-id": "totale_transato_mese_corrente", "valori": [{"importo_euro": 123.5}]},
        {"query-data-id": "solo_dati", "valori": [{"n": 1}, {"n": 2}]},
        {"query-data-id": "BAD ID", "valori": []},
        {"query-data-id": "valori_non_lista", "valori": 5},
    ]
}

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def _configured(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(settings, "pbtn_blob_sas_token", SAS)
    monkeypatch.setattr(settings, "pbtn_domains", "biz_event")
    monkeypatch.setattr(settings, "pbtn_cache_ttl_s", 900.0)
    monkeypatch.setattr(settings, "pbtn_local_dir", "")
    monkeypatch.setattr(settings, "pbtn_blob_prefix", "")
    svc.reset_cache()
    yield
    svc.reset_cache()
    monkeypatch.setattr(svc, "_transport", None)


def _serve(monkeypatch: pytest.MonkeyPatch, blobs: dict[str, object], calls: list[str]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        name = request.url.path.rsplit("/", 1)[-1]
        if name not in blobs:
            return httpx.Response(404)
        body = blobs[name]
        if isinstance(body, Exception):
            raise body
        return httpx.Response(
            200,
            content=json.dumps(body) if not isinstance(body, str) else body,
            headers={"last-modified": "Mon, 14 Dec 2026 23:10:00 GMT"},
        )

    monkeypatch.setattr(svc, "_transport", httpx.MockTransport(handler))


def test_merge_domain_joins_on_query_data_id() -> None:
    merged = svc.merge_domain("biz_event", QUERIES, DATA, "q.json", "d.json")
    assert set(merged) == {
        "totale_transato_mese_corrente",
        "ticket_medio_mese_corrente",
        "solo_dati",
    }
    assert merged["totale_transato_mese_corrente"].rows == [{"importo_euro": 123.5}]
    assert merged["totale_transato_mese_corrente"].sql == "SELECT 1"
    assert merged["ticket_medio_mese_corrente"].has_data is False
    assert merged["solo_dati"].sql is None and merged["solo_dati"].has_data is True
    # entries with an invalid id or valori are skipped
    assert "valori_non_lista" not in merged


def test_merge_domain_rejects_files_without_queries() -> None:
    with pytest.raises(svc.PbtnSourceError, match="d.json"):
        svc.merge_domain("biz_event", QUERIES, {"foo": []}, "q.json", "d.json")


@pytest.mark.asyncio
async def test_snapshot_reads_both_blobs_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _serve(monkeypatch, {"queries_biz_event.json": QUERIES, "biz_event_results.json": DATA}, calls)

    snapshot = await svc.get_snapshot()
    assert sorted(calls) == [
        "/pagopa-by-the-numbers/biz_event_results.json",
        "/pagopa-by-the-numbers/queries_biz_event.json",
    ]
    assert snapshot.domains[0].ok is True
    assert snapshot.domains[0].data_updated_at is not None
    assert snapshot.datasets["totale_transato_mese_corrente"].rows == [{"importo_euro": 123.5}]

    await svc.get_snapshot()
    assert len(calls) == 2  # served from cache

    await svc.get_snapshot(force=True)
    assert len(calls) == 4


@pytest.mark.asyncio
async def test_failed_domain_serves_last_good_copy_as_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    _serve(monkeypatch, {"queries_biz_event.json": QUERIES, "biz_event_results.json": DATA}, calls)
    await svc.get_snapshot()

    _serve(monkeypatch, {"queries_biz_event.json": QUERIES}, calls)
    snapshot = await svc.get_snapshot(force=True)
    status = snapshot.domains[0]
    assert (status.ok, status.stale) == (False, True)
    assert status.error == "biz_event_results.json: HTTP 404"
    assert snapshot.datasets["totale_transato_mese_corrente"].has_data is True


@pytest.mark.asyncio
async def test_domain_without_queries_file_is_served(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _serve(monkeypatch, {"biz_event_results.json": DATA}, calls)
    snapshot = await svc.get_snapshot()
    assert snapshot.domains[0].ok is True
    dataset = snapshot.datasets["totale_transato_mese_corrente"]
    assert dataset.has_data is True and dataset.sql is None


@pytest.mark.asyncio
async def test_errors_never_contain_the_sas_token(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _serve(
        monkeypatch,
        {
            "queries_biz_event.json": httpx.ConnectError(f"boom https://x/?{SAS}"),
            "biz_event_results.json": "not json",
        },
        calls,
    )
    snapshot = await svc.get_snapshot()
    status = snapshot.domains[0]
    assert status.ok is False and status.stale is False
    assert "SECRET" not in (status.error or "")
    assert snapshot.datasets == {}


@pytest.mark.asyncio
async def test_local_dir_replaces_blob_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "pbtn_blob_sas_token", "")
    monkeypatch.setattr(settings, "pbtn_local_dir", str(tmp_path))
    (tmp_path / "biz_event_results.json").write_text(json.dumps(DATA), encoding="utf-8")
    snapshot = await svc.get_snapshot()
    assert snapshot.domains[0].ok is True
    assert snapshot.datasets["totale_transato_mese_corrente"].rows == [{"importo_euro": 123.5}]


@pytest.mark.asyncio
async def test_not_configured_without_sas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "pbtn_blob_sas_token", "")
    with pytest.raises(svc.PbtnNotConfiguredError):
        await svc.get_snapshot()


@pytest.mark.asyncio
async def test_api_returns_snapshot_and_dataset(
    monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    calls: list[str] = []
    _serve(monkeypatch, {"queries_biz_event.json": QUERIES, "biz_event_results.json": DATA}, calls)

    response = await client.get("/api/v1/pagopa-in-numeri")
    assert response.status_code == 200
    body = response.json()
    assert body["domains"][0]["domain"] == "biz_event"
    assert body["datasets"]["totale_transato_mese_corrente"]["rows"] == [{"importo_euro": 123.5}]
    assert SAS not in response.text

    one = await client.get("/api/v1/pagopa-in-numeri/datasets/ticket_medio_mese_corrente")
    assert one.status_code == 200 and one.json()["has_data"] is False

    missing = await client.get("/api/v1/pagopa-in-numeri/datasets/non_esiste")
    assert missing.status_code == 404
    invalid = await client.get("/api/v1/pagopa-in-numeri/datasets/Non-Valido")
    assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_api_503_when_not_configured(
    monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    monkeypatch.setattr(settings, "pbtn_blob_sas_token", "")
    response = await client.get("/api/v1/pagopa-in-numeri")
    assert response.status_code == 503


def test_feature_and_permission_registered() -> None:
    feature = next(f for f in FEATURE_CATALOG if f["key"] == "pagopa_numbers")
    assert feature["route"] == "/pagopa-in-numeri"
    assert feature["action"] in ACTION_KEYS
    assert "pagopa_numbers" in DEFAULT_DISABLED_FEATURES


async def test_blobs_are_read_under_the_configured_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "pbtn_blob_prefix", "dp-pagopa-by-the-numbers/")
    calls: list[str] = []
    _serve(monkeypatch, {"biz_event_results.json": DATA}, calls)
    snapshot = await svc.get_snapshot()
    assert snapshot.domains[0].ok is True
    assert all(
        path.startswith("/pagopa-by-the-numbers/dp-pagopa-by-the-numbers/") for path in calls
    )


async def test_missing_data_file_is_reported_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "pbtn_domains", "biz_event,gpd")
    calls: list[str] = []
    _serve(monkeypatch, {"biz_event_results.json": DATA, "gpd_results.json": "{not json"}, calls)
    by_domain = {s.domain: s for s in (await svc.get_snapshot()).domains}
    assert by_domain["biz_event"].ok and not by_domain["biz_event"].missing
    assert by_domain["gpd"].missing is False  # unreadable, not absent

    svc.reset_cache()
    _serve(monkeypatch, {"biz_event_results.json": DATA}, calls)
    by_domain = {s.domain: s for s in (await svc.get_snapshot()).domains}
    assert by_domain["gpd"].ok is False and by_domain["gpd"].missing is True


async def test_id_written_by_two_domains_keeps_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "pbtn_domains", "biz_event,panoramica")
    other = {"queries": [{"query-data-id": "solo_dati", "valori": [{"n": 99}]}]}
    calls: list[str] = []
    _serve(monkeypatch, {"panoramica_results.json": other}, calls)
    snapshot = await svc.get_snapshot()
    assert snapshot.datasets["solo_dati"].domain == "panoramica"

    svc.reset_cache()
    _serve(monkeypatch, {"biz_event_results.json": DATA, "panoramica_results.json": other}, calls)
    snapshot = await svc.get_snapshot()
    assert snapshot.datasets["solo_dati"].domain == "biz_event"
    assert snapshot.datasets["solo_dati"].rows == [{"n": 1}, {"n": 2}]


@pytest.mark.asyncio
async def test_logs_explain_failures_without_the_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    from structlog.testing import capture_logs

    monkeypatch.setattr(settings, "pbtn_blob_prefix", "dp-pagopa-by-the-numbers/")
    monkeypatch.setattr(
        settings,
        "pbtn_blob_sas_token",
        "sv=2024-01-01&sr=c&sp=rl&se=2027-01-31&sig=SECRET-SIGNATURE",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, headers={"x-ms-error-code": "BlobNotFound", "x-ms-request-id": "req-1"}
        )

    monkeypatch.setattr(svc, "_transport", httpx.MockTransport(handler))
    with capture_logs() as logs:
        snapshot = await svc.get_snapshot()

    status = snapshot.domains[0]
    assert status.missing is True
    assert status.error == "dp-pagopa-by-the-numbers/biz_event_results.json: HTTP 404 BlobNotFound"
    assert "SECRET" not in repr(logs)
    config = next(e for e in logs if e["event"] == "pbtn_config")
    assert config["prefix"] == "dp-pagopa-by-the-numbers/"
    assert config["sas_permissions"] == "rl" and config["sas_expiry"] == "2027-01-31"
    fetch = next(
        e for e in logs if e["event"] == "pbtn_blob_fetch" and e["blob"].endswith("_results.json")
    )
    assert fetch["status"] == 404 and fetch["error_code"] == "BlobNotFound"
    assert fetch["request_id"] == "req-1"
    built = next(e for e in logs if e["event"] == "pbtn_snapshot_built")
    assert built["missing"] == ["biz_event"]


# --- Domains written once per year (Fatturazione_2026/fatturazione_results_2026.json) ---

FAT = {"queries": [{"query-data-id": "transazioni_fatturabili", "valori": [{"n": 2026}]}]}
FAT_2025 = {"queries": [{"query-data-id": "transazioni_fatturabili", "valori": [{"n": 2025}]}]}
FAT_QUERIES = {"queries": [{"query-data-id": "transazioni_fatturabili", "sql": "SELECT n"}]}


def _serve_paths(
    monkeypatch: pytest.MonkeyPatch, blobs: dict[str, object], calls: list[tuple[str, str]]
) -> None:
    """Serves blobs by their path inside the container, so year folders are distinguished."""

    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.removeprefix("/pagopa-by-the-numbers/")
        calls.append((request.method, name))
        if name not in blobs:
            return httpx.Response(404)
        return httpx.Response(
            200,
            content=json.dumps(blobs[name]),
            headers={"last-modified": "Tue, 22 Dec 2026 23:21:46 GMT"},
        )

    monkeypatch.setattr(svc, "_transport", httpx.MockTransport(handler))


@pytest.fixture
def _yearly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "pbtn_domains", "fatturazione")
    monkeypatch.setattr(settings, "pbtn_yearly_domains", "fatturazione")
    monkeypatch.setattr(settings, "pbtn_yearly_first_year", 2025)
    monkeypatch.setattr(svc, "_current_year", lambda: 2027)


@pytest.mark.usefixtures("_yearly")
async def test_yearly_domain_reads_the_latest_year_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    _serve_paths(
        monkeypatch,
        {
            # the old file at the root is no longer updated: it must not be read
            "fatturazione_results.json": FAT_2025,
            "Fatturazione_2026/fatturazione_results_2026.json": FAT,
            "Fatturazione_2025/fatturazione_results_2025.json": FAT_2025,
            "queries_fatturazione.json": FAT_QUERIES,
        },
        calls,
    )
    snapshot = await svc.get_snapshot()
    status = snapshot.domains[0]
    assert status.ok and status.year == 2026
    assert snapshot.years == {"fatturazione": [2026, 2025]}
    dataset = snapshot.datasets["transazioni_fatturabili"]
    assert dataset.rows == [{"n": 2026}]
    # no queries file in the year folder: the one at the root still gives the SQL
    assert dataset.sql == "SELECT n"
    assert ("GET", "fatturazione_results.json") not in calls
    assert ("HEAD", "Fatturazione_2027/fatturazione_results_2027.json") in calls


@pytest.mark.usefixtures("_yearly")
async def test_yearly_domain_prefers_the_queries_file_of_the_year(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    year_queries = {"queries": [{"query-data-id": "transazioni_fatturabili", "sql": "SELECT 2026"}]}
    calls: list[tuple[str, str]] = []
    _serve_paths(
        monkeypatch,
        {
            "Fatturazione_2026/fatturazione_results_2026.json": FAT,
            "Fatturazione_2026/queries_fatturazione_2026.json": year_queries,
            "queries_fatturazione.json": FAT_QUERIES,
        },
        calls,
    )
    snapshot = await svc.get_snapshot()
    assert snapshot.datasets["transazioni_fatturabili"].sql == "SELECT 2026"


@pytest.mark.usefixtures("_yearly")
async def test_yearly_domain_without_any_year_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    _serve_paths(monkeypatch, {"fatturazione_results.json": FAT}, calls)
    status = (await svc.get_snapshot()).domains[0]
    assert status.ok is False and status.missing is True
    assert status.error is not None and "Fatturazione_2027/" in status.error


@pytest.mark.usefixtures("_yearly")
async def test_api_serves_an_earlier_year(
    monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    calls: list[tuple[str, str]] = []
    _serve_paths(
        monkeypatch,
        {
            "Fatturazione_2026/fatturazione_results_2026.json": FAT,
            "Fatturazione_2025/fatturazione_results_2025.json": FAT_2025,
        },
        calls,
    )
    response = await client.get("/api/v1/pagopa-in-numeri/domains/fatturazione?year=2025")
    assert response.status_code == 200
    body = response.json()
    assert body["domains"][0]["year"] == 2025
    assert body["years"] == {"fatturazione": [2026, 2025]}
    assert body["datasets"]["transazioni_fatturabili"]["rows"] == [{"n": 2025}]
    assert SAS not in response.text

    # an earlier year without a file is reported as missing, not as an error
    monkeypatch.setattr(settings, "pbtn_yearly_first_year", 2024)
    empty = await client.get("/api/v1/pagopa-in-numeri/domains/fatturazione?year=2024")
    assert empty.status_code == 200
    assert empty.json()["domains"][0]["missing"] is True

    assert (await client.get("/api/v1/pagopa-in-numeri/domains/gpd?year=2025")).status_code == 404
    assert (
        await client.get("/api/v1/pagopa-in-numeri/domains/fatturazione?year=2023")
    ).status_code == 404
    assert (
        await client.get("/api/v1/pagopa-in-numeri/domains/fatturazione?year=2030")
    ).status_code == 404


async def test_full_snapshot_exposes_years_in_the_api(
    monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    calls: list[str] = []
    _serve(monkeypatch, {"biz_event_results.json": DATA}, calls)
    body = (await client.get("/api/v1/pagopa-in-numeri")).json()
    assert body["years"] == {}
    assert body["domains"][0]["year"] is None
