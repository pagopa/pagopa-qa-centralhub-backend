# QA Hub — Backend

FastAPI backend for QA Hub. Serves the REST API consumed by `qa-hub-frontend`.

## Prerequisites

- Python 3.12+
- [uv](https://docs.astral.sh/uv/) (recommended) or pip
- Docker + Docker Compose (for Postgres + Redis)

## Setup

```bash
# Install uv (if not installed)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install dependencies
uv sync

# Start Postgres + Redis
docker-compose up -d postgres redis

# Copy env and fill in values
cp .env.example .env

# Run database migrations
uv run alembic upgrade head

# Start dev server
uv run uvicorn app.main:app --reload --port 8000
```

API docs: http://localhost:8000/docs  
OpenAPI JSON: http://localhost:8000/api/v1/openapi.json

Behind Azure APIM only the operations imported from `openapi/qa-hub-be.json` are reachable, so the built-in `/docs` and `/api/v1/openapi.json` are not. The portal's "API Docs" page therefore reads the specification from the regular endpoint `GET /api/v1/meta/openapi`, which is part of the imported specification: after adding it, re-import the specification in APIM. (`/api/v1/docs` is the Knowledge Base API, not Swagger UI.)

## Run tests

```bash
uv run pytest
```

## Lint + type-check

```bash
uv run ruff check .
uv run mypy .
```

## Project structure

```
app/
├── main.py                 # FastAPI app factory + middleware
├── config.py               # pydantic-settings
├── deps.py                 # Shared FastAPI dependencies
├── api/v1/
│   ├── bdd.py              # Gherkin Generator: projects, scenarios, generate (SSE), settings, Ollama controls
│   ├── jira.py             # Jira KPI: /overview /trend /sanp/overview /sanp/trend /data/overview /data/trend
│   ├── gpd_position.py     # GPD Positions Data Hub: GET /snapshots, POST /sync
│   ├── docs.py             # Docs & Knowledge Base CRUD + HTML proxy
│   ├── users.py            # GET/PATCH /api/v1/users, POST /api/v1/users/sync-login
│   ├── roles.py            # GET /api/v1/roles (role/permission matrix), PATCH /api/v1/roles/{role}
│   ├── releases.py         # Release Status: status, summary, application detail, manual sync, catalog
│   └── ...
├── core/
│   ├── permissions.py      # ACTION_CATALOG, ACTION_KEYS, EDITABLE_ROLES, compute_role_matrix
│   └── ...                 # DB engine, security helpers
├── models/                 # SQLAlchemy ORM models (incl. Role, User.role FK)
├── schemas/
│   ├── bdd.py              # BDD request/response models (SettingsOut, ScenarioOut, ...)
│   ├── gpd_position.py     # GpdPositionSnapshotOut, GpdPositionSyncStatusOut, ...
│   ├── user.py             # UserOut, UserListResponse, UserUpdate, sync-login schemas
│   ├── role.py             # RoleOut, RoleMatrixResponse, RolePermissionUpdate
│   ├── status_page.py      # Release Status request/response models
│   └── ...
├── services/
│   ├── bdd.py              # BDD CRUD + settings encryption/decryption
│   ├── bdd_ai.py           # AI provider abstraction (Ollama, Claude)
│   ├── bdd_parsers.py      # Source parsers (Confluence, PDF, DOCX, text)
│   ├── jira.py             # JiraClient (board/queue/jql), compute_overview, compute_trend
│   ├── gpd_position.py     # parse_report_line, sync_from_source, list_snapshots, get_sync_status
│   ├── github.py           # GitHubClient (Contents API + Actions API: list_workflow_runs, get_job_log)
│   ├── users.py            # sync_login, list_users, update_user
│   ├── roles.py            # get_role_matrix, update_role_permissions
│   ├── status_page.py          # Release Status read model (status, summary, application detail)
│   ├── status_page_sync.py     # Sync run: advisory lock, sync status, deploy events
│   ├── status_page_sources.py  # Version readers (repo via GitHub, DEV/UAT/PROD via platform info endpoint)
│   ├── status_page_catalog.py  # Catalog CRUD (products, applications) with audit log
│   ├── status_page_versions.py # Version parsing and comparison
│   └── ...
├── messaging/              # QA Messaging Hub: envelope, catalog, rules, bus, transport, dispatcher, inbox, scanners
└── tasks/                  # Celery/Arq background workers (sync_gpd_position, sync_status_page, ...)
alembic/                    # DB migration scripts
tests/                      # pytest test suite
docker-compose.yml
```


## Quality Gate

`POST /api/v1/quality-gate/runs` lancia il workflow TAS (`test-automation-service.yml` di `pagopa/pagopa-platform-integration-test`) con `isQualityGateRun=true` tramite `workflow_dispatch`. Il backend fissa repository, workflow, ref e `caller_id`, genera il `correlation_id` (`qg-<uuid>`, quindi la run si chiama `tas-qg-<uuid>`) e valida gli input (`test_suite` come nome ben formato ed eventualmente nella lista `QG_LAUNCH_SUITES`, `test_type` in `integration|e2e|api`, `environment` in `dev|uat`, `tags` solo caratteri ammessi). Ogni richiesta scrive una riga in `audit_logs` (`quality_gate.run.dispatch`, esito `dispatched` o `failed`).

`GET /api/v1/quality-gate/runs/{correlation_id}` restituisce lo stato live della run letto da GitHub Actions (cerca per run-name `tas-<correlation_id>` tra le run `workflow_dispatch`): `state` è `pending` (GitHub non l'ha ancora elencata), `queued`, `in_progress` o `completed`; `conclusion` (`success`, `failure`, `cancelled`, ...) è valorizzata solo a run completata. Accetta solo id nel formato `qg-<32 hex>`.

`GET /api/v1/quality-gate/runs` elenca le run lanciate dall'Hub (nome `tas-qg-…`) che sono in corso o partite nell'ultima ora, dalla più recente (max 20), con lo stesso payload dello stato singolo. Non salva nulla: GitHub è la fonte di verità, quindi una run fallita o annullata prima di scrivere il report resta visibile per un'ora. Le run lanciate a mano dal repository TAS non hanno il prefisso `tas-qg-` e non compaiono.

`DELETE /api/v1/quality-gate/test-runs/{run_id}` elimina una singola run (le righe in `test_executions` seguono per cascade). Funziona solo per run con `test_origin = QG` (403 per TAS/NRT, 404 se non esiste) e scrive una riga in `audit_logs` (`quality_gate.run.delete`). Il report Allure già pubblicato non viene rimosso.

Prima di lanciare una run il backend verifica che esista `src/<tipo>/<suite>` nel repository TAS (letto con l'API contents di GitHub, cache di 60 secondi): se la combinazione suite/tipo non esiste risponde 422 con i tipi disponibili invece di sprecare una run. Se il repository non è leggibile (permessi, indisponibilità GitHub) la verifica viene saltata e il lancio procede. `GET /api/v1/quality-gate/suites` espone le suite lanciabili con i loro tipi (`available: false` quando la lettura non è possibile) per la tendina del form. `GET /api/v1/quality-gate/test-runs/{run_id}` restituisce una singola run Quality Gate con la sua suite (stessa forma della lista `/nrts`) e alimenta la pagina del report apribile da link; è protetta lato frontend dal permesso `view:qg_report`, attivo di default per tutti i ruoli, guest compreso (404 se la run non esiste, 403 se non è una run QG). `GET /api/v1/quality-gate/test-runs/{run_id}/scenarios` restituisce tutti gli scenari di una run Quality Gate (anche i passati, senza il payload Allure grezzo) per costruire il report della run; stessi errori dell'eliminazione (404, 403 per run non QG). Lo stesso report esiste per le run TAS: `GET /api/v1/test-metrics/tas/test-runs/{run_id}` e `GET /api/v1/test-metrics/tas/test-runs/{run_id}/scenarios` hanno la stessa forma e gli stessi errori degli endpoint Quality Gate (403 se la run non è TAS); la pagina del frontend è protetta dal permesso `view:tas_report`, attivo di default per tutti i ruoli, guest compreso. Lo stesso vale per le run NRT (ogni origine diversa da TAS e QG, come nella lista `/nrts`): `GET /api/v1/test-metrics/nrts/test-runs/{run_id}` e `.../scenarios`, pagina protetta da `view:nrts_report`. Il pannello «Live» della mappa EA (`GET /api/v1/ea/live`) riporta per ogni run del feed `run_id` e `origin`, così il frontend apre il report della run nel Hub (TAS, QG o NRT). La colonna `test_runs.gha_run_url` (migrazione 0029) contiene il link alla run GitHub Actions che ha eseguito i test: la scrive il processo di ingestion del repository TAS (`populate_tables.py`) tramite `POST /test-metrics/test-runs`; è vuota per le run precedenti.

### Lancio, stato ed eliminazione per TAS e NRT

Le pagine TAS e NRT hanno le stesse operazioni del Quality Gate; il servizio `app/services/quality_gate.py` è parametrico sull'origine (`QG`, `TAS`, `NRT`) e le rotte stanno in `app/api/v1/run_launch.py`, montate sotto `/api/v1/test-metrics`:

| Origine | Lancio | Stato / elenco | Eliminazione | Nome run GitHub |
|---|---|---|---|---|
| TAS | `POST /tas/runs` | `GET /tas/runs`, `GET /tas/runs/{correlation_id}` | `DELETE /tas/test-runs/{run_id}` | `tas-<hex32>` |
| NRT | `POST /nrts/runs` | `GET /nrts/runs`, `GET /nrts/runs/{correlation_id}` | `DELETE /nrts/test-runs/{run_id}` | `nrt-<hex32>` |

- **TAS** usa lo stesso body del Quality Gate e lo stesso workflow (`test-automation-service.yml`), ma con `isQualityGateRun=false` e un `correlation_id` senza prefisso (`<hex32>`, quindi la run si chiama `tas-<hex32>`, non `tas-qg-…`); valgono gli stessi controlli (allowlist, esistenza di `src/<tipo>/<suite>`).
- **NRT** lancia `nrt-main-dispatch-tests.yml` (impostazione `NRT_WORKFLOW_FILE`) con `{"suites": "all" | [ids], "target_env": "dev" | "uat"}`; il backend passa al workflow `suites`, `target_env` e `correlation_id`. Prima del dispatch verifica gli id e l'ambiente sul registro `.github/nrt-suites.json` del repository TAS (cache di 60 secondi) e risponde 422 per suite sconosciute o per un ambiente senza suite; se il registro non è leggibile salta la verifica. `GET /nrts/launch-options` espone suite, etichette e ambienti supportati per il form.
- L'elenco e lo stato riconoscono solo le run lanciate dall'Hub, con pattern esatti sul nome (`tas-qg-<hex32>`, `tas-<hex32>`, `nrt-<hex32>`): le run lanciate da altri sistemi (`tas-<loro id>`) non compaiono. I `correlation_id` TAS e NRT sono `<hex32>` (422 per altri formati).
- L'eliminazione accetta solo run dell'origine della rotta (403 altrimenti, 404 se non esiste): per NRT vale «qualunque origine diversa da TAS e QG». Scrive in `audit_logs` (`quality_gate.run.delete`, con `origin` nel dettaglio); i lanci scrivono `tas.run.dispatch` e `nrt.run.dispatch`.
- I permessi `run:tas` e `run:nrt` (lancio ed eliminazione, stessi default di `run:qg`) sono applicati dal frontend; le rotte non hanno controlli per azione.
- La colonna `test_runs.note` (migrazione 0030) contiene una nota generale facoltativa sulla run, modificabile dal dettaglio NRT tramite `PUT /test-metrics/nrts/update` (stringa vuota = nota rimossa), in aggiunta alla `revision_note` per scenario.

Richiede `TAS_GITHUB_TOKEN` con **Actions: Read and write** sul repo TAS (503 se manca, 502 su errore GitHub). Le run QG sono lette con `origin=QG` da `/test-metrics/nrts`, `/nrts-suites` e `/suites/all`; senza `origin` le pagine NRT escludono sia TAS sia QG.

> Finché `verify_jwt` non è implementato l'endpoint non ha autenticazione lato server: le uniche protezioni sono le guardie sugli input e l'audit log.

## Release Status

Port of the pagoPA status page: for each application it shows the deployed version on repo, DEV, UAT and PROD, plus the test linkage and deploy history. API under `/api/v1/releases` (`/status`, `/summary`, `/applications/{id}`, `/versions`, `/sync-status`, `/sync`, `/catalog/*`); `GET /versions?product_key=<key>&env=DEV|UAT|PROD` returns the last stored version of one application in one environment (the last good read is kept when a later read fails; check `read_status`/`checked_at`; 404 if the application is not cataloged or never read). Catalog changes are written to the audit log.

- **Data**: five tables, `sp_products`, `sp_applications`, `sp_version_state`, `sp_deploy_events`, `sp_sync_status`. Migration `0032` creates them and seeds 14 products and 53 applications.
- **Sync**: task `app.tasks.sync_status_page.sync_status_page`, run by Celery beat every 900 s (`STATUS_PAGE_SYNC_INTERVAL_S`) or on demand with `POST /api/v1/releases/sync` (202). A Postgres advisory lock prevents concurrent runs. Without `GITHUB_TOKEN` the sync ends as `FAILED`.
- **Hidden entries**: a product or an application can be marked `hidden` from the catalog (`hidden` on `POST`/`PATCH /catalog/products` and `/catalog/applications`). Hidden applications (own flag or product flag) are left out of `/status` and `/summary`, so the Overview KPI ignores them; they stay in the catalog, are still synced, and are still served by `/applications/{id}` and `/versions`.
- **Manual applications**: an application with `version_source=MANUAL` (default `AUTO`) has its DEV, UAT and PROD versions entered in the catalog through `manual_versions` (`{"DEV": "...", "UAT": "...", "PROD": "..."}`, only the keys sent change, empty string clears, max 100 chars; 422 if the application is not `MANUAL`). The sync reads only its REPO version. Manual values are stored in `sp_version_state` with `read_status=MANUAL`, count as readable (drift is computed), a change creates a deploy event, and `/versions` serves them like read versions. Changes are audited as `status_page.application.versions` (before/after per target); other catalog field changes use `status_page.application.update`. Migration `0033` adds the `hidden` and `version_source` columns.

- **Settings** (all optional, defaults shown):

```env
STATUS_PAGE_DEV_BASE_URL=https://api.dev.platform.pagopa.it
STATUS_PAGE_UAT_BASE_URL=https://api.uat.platform.pagopa.it
STATUS_PAGE_PROD_BASE_URL=https://api.platform.pagopa.it
STATUS_PAGE_INFO_PATH=/shared/statuspage/v1/info
STATUS_PAGE_SYNC_CONCURRENCY=10
STATUS_PAGE_HTTP_TIMEOUT_S=10.0
STATUS_PAGE_SYNC_INTERVAL_S=900.0
STATUS_PAGE_RUNS_MATCH_VERSION=false
```

- **Change summaries and technology badge**: after each sync the task runs an enrichment step (`app/services/status_page_enrich.py`) that fills two cache tables: `sp_change_summaries` (the PRs and commits between two deployed versions of a repository, built from a GitHub compare of the two resolved tags) and `sp_tech_stacks` (language and runtime version of a repository). It is bounded by `STATUS_PAGE_ENRICH_BATCH=40` items per run and stops when the remaining GitHub rate limit falls below `STATUS_PAGE_GITHUB_RESERVE=1000`, so it never starves the version sync (same `GITHUB_TOKEN` budget); failures are retried up to 3 times and never fail the sync. The policy is reliable data or nothing: a summary needs two resolved tags and a version is shown only when parsed from the runtime image or a build file, otherwise the entry is `UNAVAILABLE` and no badge or summary is shown. `/status` rows carry `stack` (only for `OK`), and each event of `/applications/{id}` carries `changes` (`null` for the baseline, `PENDING` until computed, plus `compare_url`). How the language and version are detected, per language: [docs/status-page/technology-detection.md](docs/status-page/technology-detection.md).

- **Targeted refresh**: `POST /api/v1/releases/applications/{id}/refresh` and `POST /api/v1/releases/products/{id}/refresh` (body `{"user": ...}`) read the versions of one application, or of the visible applications of one product, right away with the sync's readers and return the updated rows (same shape as `/status`). An application read less than 30 s ago (by the sync or another refresh) is not read again and its stored state is returned; a failed read comes back as that cell's error state. Refreshes hold the sync advisory lock (671) in shared mode for their transaction, so a refresh during a full sync gets `409`; a starting full sync first takes lock 673 (refreshes probe it and get `409` too, so new refreshes cannot starve it) and then waits up to 120 s for the running refreshes to finish; each application row is locked while it is read and written. A refresh that detects a new version enqueues the enrichment task and never touches `sp_sync_status`. Hidden applications and products are neither read nor returned (`404` for a hidden application). The UI is gated by `refresh:status_page`, open to every role including guest.

- **Test linkage**: runs are found through the application's `test_object`. With `STATUS_PAGE_RUNS_MATCH_VERSION=false` (default) `test_object_version` is ignored: a deployed version gets the runs started on that environment while it was deployed, from the moment the previous version was last seen until the next deploy. Set it to `true` to match the run's `test_object_version` against the deployed version instead.

**Network requirement**: the backend must reach `https://api.{dev.,uat.,}platform.pagopa.it/shared/statuspage/v1/info` for all three environments. To check it from a backend pod (the image has no curl):

```bash
python - <<'EOF'
import httpx
for host in ("api.dev.platform.pagopa.it", "api.uat.platform.pagopa.it", "api.platform.pagopa.it"):
    url = f"https://{host}/shared/statuspage/v1/info?product=afmcalculator"
    try:
        r = httpx.get(url, timeout=10)
        print(host, r.status_code, r.text[:120])
    except Exception as e:
        print(host, "FAILED", type(e).__name__, e)
EOF
```

## QA Messaging Hub

An event-driven messaging backbone for the QA Hub. Producers deposit **events** (CloudEvents 1.0) that say
*what happened*; routing rules in code decide *who is told and how*; independent **consumers** act on them.
The first consumer is the **inbox**: the bell and the "Messaggi" page of the frontend, filtered by the user's
role. Types, policies and rules: [docs/messaging/event-catalog.md](docs/messaging/event-catalog.md). Design:
`docs/superpowers/specs/2026-11-22-qa-messaging-hub-design.md`.

```
producers                    app/messaging                                   consumers
backend code ──publish()──┐  validate ─► deduplicate ─► route (rules.py) ─►  msg_events + msg_deliveries
QG ingestion, scanners    │                                                        │ dispatcher (Celery, 30 s)
POST /messaging/events ───┘                                                        ▼
                                                                          handler(event, ctx) ─► inbox ─► API ─► bell
```

- **Producers** call `publish(session, event)` (no commit: the event is written in the caller's transaction, a
  transactional outbox) and, for periodic scans, `clear_condition(session, key)`. After committing they may call
  `wake_dispatcher()`; the beat schedule recovers from any failure. External producers use
  `POST /api/v1/messaging/events`; like the rest of the API it is reachable only through Azure APIM (subscription
  key), so it has no key of its own.
- **Deduplication.** Every event type declares `occurrence` or `condition`. A `condition` (for example
  "NRT runs pending review") is reported once and again only when a new member appears.
- **Delivery** is at-least-once with no ordering: a Celery task claims due deliveries with a lease, runs the
  handler outside any transaction (60 s timeout), and records the result. Failures back off 1 min, 5 min, 30 min,
  2 h, 6 h; the sixth failure marks the delivery `DEAD`. Handlers must be idempotent and keyed by `event.id`.
- **Inbox API** (`/api/v1/messaging`): `GET /inbox`, `GET /inbox/summary` (`unread`, `total`, `max_unread_severity`,
  so the bell can tell "no messages" from "all read"), `POST /inbox/{id}/read`, `POST /inbox/read-all`. Permission
  `view:inbox` (off for `guest`). **Interim identity:** until `verify_jwt` is implemented the routes read the
  user's email from the `X-User-Email` header, as trustworthy as the rest of the unauthenticated API; an unknown
  or inactive user gets an empty inbox. Only `get_inbox_user` changes when real authentication lands.
- **Settings:** `MESSAGING_RETENTION_DAYS` (90), `MESSAGING_SCAN_INTERVAL_S` (900),
  `MESSAGING_DISPATCH_INTERVAL_S` (30). Tasks: `app.tasks.messaging.dispatch_messages`, `scan_conditions`,
  `purge_messages`.
- **Re-queue a dead delivery:**
  `UPDATE msg_deliveries SET status='PENDING', attempts=0, next_attempt_at=now(), lease_until=NULL WHERE id='<id>';`

### Replacing Postgres with Azure Service Bus

The architecture is built so that Azure Service Bus can replace the Postgres transport later without touching
producers, rules or handlers. Nothing needs it today (all producers are in or reach the backend, volumes are tens
of events per day); consider it when a consumer or producer cannot reach the backend, throughput grows well
beyond tens of events per hour, or native fan-out and dead-letter operations become necessary.

*Stays stable:* the producer contract (`publish()`, the ingest route, the CloudEvents envelope); routing rules and
their output (deliveries with `consumer` and `params`); deduplication (it runs at acceptance, before any
transport); scanners; consumer handlers (`handle(event, ctx)`); the inbox table, API and frontend.

*Changes:* only what moves a delivery from "accepted" to "handler called" (`app/messaging/transport.py`).
`msg_events` and `msg_deliveries` become the **outbox** (events are still written in the business transaction); a
relay task publishes one Service Bus message per delivery to a topic with application properties `consumer` and
the delivery params and `MessageId = event.id`; one subscription per consumer with a trivial filter on
`consumer`; a receiver per consumer calls the same handler. Service Bus provides locks, retry and dead-letter, so
the custom backoff is retired for that transport. A consumer outside the backend (for example an Azure Function
posting to Slack) reads its subscription directly; the CloudEvents envelope is its contract.

*Rules that keep this true* (enforced in review): (1) only `app/messaging` reads or writes `msg_*` tables;
(2) handlers are idempotent and keyed by `event.id`; (3) nothing depends on delivery order across events;
(4) handlers do not query delivery state; (5) routing stays in `rules.py`, not in subscription filters; (6) the
transport sits behind the `Transport` interface (`enqueue`, `drain_due`), and
`tests/messaging/test_transport_contract.py` defines what any implementation must satisfy.

## Environment variables

See `.env.example` for the full list. Key variables:

```env
DATABASE_URL=postgresql+asyncpg://qachub:changeme@localhost:5432/qachub
SECRET_KEY=<genera con: openssl rand -hex 32>   # usato per cifrare API key BDD in DB
GITHUB_TOKEN=ghp_xxxxxxxxxxxx
CORS_ORIGINS=["http://localhost:3000"]
```

BDD settings (AI provider, Confluence token, Claude API key) are stored encrypted in the database and managed via `PUT /api/v1/bdd/settings`. They are **not** read from environment variables.

### Celery queue

`CELERY_QUEUE` selects the queue, exchange and routing key used by CentralHub.
The default is `qa-centralhub`, including local Docker Compose. Set the same value
in the environment of the API, worker and beat processes. Use a unique name per
application/environment when sharing Redis; do not use the generic `celery` queue.

Start a local worker with `uv run celery -A app.tasks worker --loglevel=info`.
Without `-Q`, the worker consumes the queue configured by `CELERY_QUEUE`; no
separate command override is needed when changing the queue name.
See [Helm deployment notes](helm/README.md#celery-queue-isolation) for rollout and
verification.

### Jira integration

Requires `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` in `.env`.

- **Testing board** (`BOARD_TESTING = 597`): fetched via Agile board API
- **SANP/Data queues** (`QUEUE_SANP = 1919`, `QUEUE_DATA = 1416`, `SD_PIDM = 85`): two-step fetch — issue keys from JSM Queue API, full details from `POST /rest/api/3/search/jql`
- `compute_overview` returns status/component/type/assignee breakdowns and 5 alert lists (no_estimate, backlog_old, blocked_old, open_old, in_progress_old)
- `open_old`: issue in open/pending statuses with no update for > 5 days
- `in_progress_old`: issue in progress/review statuses with no update for > 10 days

### GPD Positions Data Hub

Snapshot giornalieri delle posizioni debitorie GPD, sincronizzati dai run del workflow `gpd_report.yml` del repo `pagopa/pagopa-qa` (richiede `GITHUB_TOKEN` con accesso alle Actions di quel repo).

- `GET /api/v1/gpd-position/snapshots`: lista snapshot ordinati per `report_date` + stato ultimo sync
- `POST /api/v1/gpd-position/sync`: trigger sync manuale (503 se manca `GITHUB_TOKEN`, 502 su errori GitHub API)
- `app/services/gpd_position.py`: `sync_from_source` itera i run di successo dal più recente, scarica e concatena i log di **tutti** i job di ciascun run, estrae la riga `report data {dict}` con `parse_report_line` (regex + `ast.literal_eval`) e mappa i campi su `GpdPositionSnapshot`. Backfill di 90 giorni al primo sync, poi incrementale (si ferma al primo `run_id` già noto)
- Task Celery `sync_gpd_position_snapshots` schedulato ogni 24h (vedi `app/tasks/schedule.py`)

Vedi `../README.md` per il dettaglio dell'algoritmo di sync.

### pagoPA in numeri

Vista direzionale "pagoPA in numeri" (pagoPA by the Numbers). Un job giornaliero scrive, per ogni dominio di `PBTN_DOMAINS`, un JSON di risultati nel container `PBTN_BLOB_CONTAINER` dello storage account `PBTN_BLOB_ACCOUNT_URL`, nella cartella `PBTN_BLOB_PREFIX` (default `dp-pagopa-by-the-numbers/`, vuoto = radice):

- dati (`PBTN_DATA_BLOB_PATTERN`, default `{domain}_results.json`): `{"queries": [{"query-data-id": "...", "valori": [{...}]}]}`
- query, facoltativo (`PBTN_QUERIES_BLOB_PATTERN`, default `queries_{domain}.json`): `{"queries": [{"query-data-id": "...", "sql": "..."}]}`. Se manca (404) il dominio è servito senza SQL.

Domini attuali: `biz_event`, `panoramica`, `fatturazione`, `gpd`, `gpd_top_10_enti`, `pan_top_10_enti`, `psp_kpi`.

`app/services/pagopa_numbers.py` legge i file con una GET sull'URL con SAS (`PBTN_BLOB_SAS_TOKEN`, da Key Vault: segreto `core-sftp-pagopa-by-the-numbers-sas-token`), li unisce per `query-data-id` e tiene il risultato in cache per `PBTN_CACHE_TTL_S` secondi. Se un dominio non si legge, viene servita l'ultima copia buona marcata `stale`; se il file dati non esiste ancora (404) il dominio è marcato `missing`, e il frontend lo mostra come "in arrivo" e non come errore. Il SAS non compare mai in log, errori o risposte. Il `query-data-id` è la chiave con cui il frontend colloca ogni valore.

- `GET /api/v1/pagopa-in-numeri`: tutti i dataset per `query-data-id`, con lo stato e la data di aggiornamento di ogni dominio (503 se manca il SAS)
- `GET /api/v1/pagopa-in-numeri/datasets/{query_data_id}`: un solo dataset (404 se non esiste)
- `POST /api/v1/pagopa-in-numeri/refresh`: rilegge subito i file

La voce di menu (`pagopa_numbers`, permesso `view:pagopa_numbers`) è disattivata di default: la abilita un superadmin da Impostazioni.

### SANP Health

SANP Health importa dal repository `pagopa/pagopa-api` i report del workflow GitHub Actions `daily_api_spec_drift_detector.yaml`. Il deployment deve fornire `GITHUB_TOKEN` con permesso repository **Actions: Read**. Il polling Celery Beat viene eseguito ogni ora e conserva i run completati negli ultimi sette giorni; i risultati MAIN sono esclusi.

Endpoint disponibili sotto `/api/v1/sanp-health`:

- `GET /reports`: storico dei run conservati;
- `GET /reports/latest`: ultimo report completo, con eventuale stato stale;
- `GET /reports/{run_id}`: matrice e dettaglio di un run;
- `GET /sync-status`: esito dell'ultimo tentativo di sincronizzazione;
- `POST /sync`: sincronizzazione manuale, usata dal pulsante **Sincronizza ora** del frontend.

Il sync manuale e quello schedulato condividono lo stesso servizio e sono serializzati. Un errore GitHub o di un artifact non elimina l'ultimo report completo; i run parziali vengono ritentati finché gli artifact restano disponibili.

### Indicatori dell'Overview

La pagina Overview del portale legge `GET /api/v1/test-metrics/avg-pass-rate` (pass rate medio delle suite NRT) e `GET /api/v1/test-metrics/pending-runs`, che conta le run con esito di revisione `PENDING` da analizzare: `{ "total", "nrt", "qg" }`. Valgono le stesse regole delle liste NRT e Quality Gate, così il numero corrisponde alle run che il revisore ritrova: run terminate negli ultimi 30 giorni (`NRT_LIST_WINDOW_DAYS`), NRT con origine diversa da `TAS` e `QG`, Quality Gate con origine `QG`; le TAS sono escluse perché nel portale sono in sola lettura e non si possono revisionare.

### Scenari flaky

Design: [docs/superpowers/specs/2026-11-14-flaky-scenarios-management-design.md](docs/superpowers/specs/2026-11-14-flaky-scenarios-management-design.md).

Il flag flaky appartiene allo scenario (`test_object` + `test_type` + `scenario_name`), non alla versione: tabella `qachub.flaky_registry` (migrazione 0031, che copia i flag di `flaky_scenarios`, ora non più scritta). L'indice di flakiness è calcolato per ambiente in `qachub.flaky_scores` da `app/services/flaky_scoring.py`: run con trigger CRON, CI_PIPELINE o TAS, escluse le Quality Gate (origine `QG`, che l'ingestion invia con trigger CI_PIPELINE) e le run MANUAL, degli ultimi `FLAKY_WINDOW_DAYS` giorni (max `FLAKY_MAX_RUNS` per scenario), flip rate e pass-on-retry pesati per recenza (`FLAKY_HALF_LIFE_DAYS`), punteggio 0–100 e livello 1–5 (`FLAKY_LEVEL_THRESHOLDS`), stato `BROKEN` con le ultime `FLAKY_BROKEN_STREAK` run fallite, `INSUFFICIENT_DATA` sotto `FLAKY_MIN_RUNS` run.

Il ricalcolo gira ogni giorno alle 12:00 ora italiana (Celery beat `recompute-flaky-scores-daily`) oppure da `POST /recompute`; i due sono serializzati da un advisory lock e l'esito è in `qachub.flaky_recompute_status`.

Endpoint disponibili sotto `/api/v1/flaky` (frontend: `view:flaky` per leggere, `manage:flaky` per flag e ricalcolo; l'utente viaggia nel body come `user`):

- `GET /scenarios`: lista paginata con filtri `env`, `test_object` (ripetibile), `scenario_name` (ripetibile, nome esatto), `flag`, `min_level`, `hint` (`to_mark`, `to_unmark`, `broken`), `q`;
- `GET /summary`: conteggi dei box di hint con gli stessi filtri (escluso `hint`);
- `GET /scenarios/history`: esecuzioni usate per il calcolo di uno scenario in un ambiente;
- `PUT /scenarios/flag`: marca o smarca uno scenario, con audit log `flaky.mark` / `flaky.unmark`;
- `POST /recompute` e `GET /recompute/status`: ricalcolo manuale (409 se già in corso) e ultimo esito.

Gli endpoint storici `POST /test-metrics/flaky-scenarios/save` e `GET /test-metrics/flaky-scenarios` mantengono il contratto ma leggono e scrivono il registro.

### EA Map

Mappa di Enterprise Architecture della piattaforma pagoPA (Blueprint, Architettura, Data Lake, Infrastruttura, Matrice QA, Guida). Il design completo è in `docs/ea-map/DESIGN.md`; la parte Data Lake in `docs/ea-map/DESIGN-data-lake.md`; la vista Infrastruttura in `docs/ea-map/DESIGN-infra.md`.

I dati vivono nelle tabelle `ea_*` (migrazioni `0019`, `0020`, `0021` e `0023`). Il primo caricamento importa la knowledge base prodotta dagli script di discovery:

```bash
uv run python -m scripts.ea_import                         # seed in scripts/data/ea_kb_seed.json
uv run python -m scripts.ea_import path/to/kb.json --replace  # ricarica da zero
```

Endpoint disponibili sotto `/api/v1/ea`:

- `GET /kb`: knowledge base completa nel formato usato dalle viste;
- `GET /nodes/{id}`: dettaglio di un nodo con legami in ingresso e uscita, segnali QA e documentazione;
- `GET /nodes/{id}/impact?depth=3`: elementi a monte e a valle (CTE ricorsiva);
- `GET /nodes/{id}/history`: storico delle modifiche manuali (tabella `ea_edit_log`).

Endpoint di modifica (nel frontend dietro `edit:ea_map`, i dati QA dietro `edit:ea_qa`; l'attore viaggia nel body come negli altri moduli):

- `POST /edges`, `PATCH /edges/{id}`, `POST /edges/{id}/verify`, `POST /edges/{id}/remove`: aggiunta, correzione, conferma e rimozione logica di un legame;
- `POST /nodes`, `PATCH /nodes/{id}`: creazione (componente, sistema esterno, datastore) e correzione di un nodo;
- `PATCH /nodes/{id}/qa`: campi QA manuali (`under_qa`, `tas_ci_override`, `qa_owner`, `qa_notes`).

Sincronizzazione con GitHub e Confluence (settimanale via Celery beat, oppure `POST /sync` dal pulsante "Sincronizza ora"):

- `POST /sync` (202, 409 se già in corso), `GET /sync-status`, `GET /sync-runs`;
- `GET /changes?status=pending,conflict`, `POST /changes/{id}/approve` · `/reject`, `POST /changes/bulk`: coda di revisione (nel frontend dietro `review:ea_map`).

Usa `GITHUB_TOKEN` (deve poter leggere anche il repo privato del Nodo) e, per Confluence, `JIRA_BASE_URL` / `JIRA_EMAIL` / `JIRA_API_TOKEN`. Da riga di comando:

```bash
uv run python -m scripts.ea_sync --dry-run   # calcola tutto e mostra le proposte, senza scrivere
uv run python -m scripts.ea_sync             # esecuzione reale
```

Ogni legame dichiara `origin` (`helm`, `infra_rule`, `curated`, `manual`, `contract`, `contract_rule`) e `status`; solo i legami `active` e `verified` sono serviti alle viste.

#### Impatto dei rilasci e assistente della mappa

Due funzioni di sola lettura calcolate sul grafo che la mappa mostra (`app/services/ea/graph_index.py`):

- `POST /impact/release` con `{"url": "<PR o confronto GitHub>"}` oppure `{"repo", "base", "head"}`: legge i file cambiati (`GITHUB_TOKEN`), li classifica (contratto API, dati, configurazione, codice, test, pipeline, documentazione), risale a chi chiama il componente, ai dati a valle e alle dipendenze, assegna un rischio a ciascun elemento e propone le suite da eseguire, le lacune di test e i processi SANP coinvolti (`app/services/ea/release_impact.py`).
- `risk_explain` nella risposta di `POST /impact/release` spiega il rischio della modifica, le categorie e i file che lo determinano, e l'eventuale promozione per numero di chiamanti diretti.
- `GET /impact/rules` restituisce le categorie e i relativi rischi, le regole che determinano il rischio della modifica, la soglia di promozione e la profondità di propagazione usate dall'analisi.
- `POST /assistant/chat` con la conversazione e il contesto della vista: Pagoda usa Gemini o Groq con function calling e solo strumenti di lettura sul grafo (ricerca, scheda, impatto, lacune QA, impatto di una PR, evidenziazione). Cita i nodi come `[[id]]`. Il provider si sceglie a runtime nei Settings Pagoda; senza la sua chiave sul backend risponde 503. La tab Impatto non usa un LLM e non dipende da questa scelta.
- `GET /assistant/settings` e `PUT /assistant/settings`: configurazione globale per ambiente, persistita nella tabella singleton `ea_assistant_settings` (migration **0024**). Campi: `provider` (`gemini` o `groq`), `gemini_model`, `groq_model`, `fallback_enabled`. Il GET restituisce anche `configured`, con due booleani sulla presenza delle chiavi, mai le chiavi stesse. Il PUT rifiuta campi extra, modelli vuoti e provider attivi senza secret. Le richieste successive rileggono la configurazione dal DB; quelle in corso non cambiano motore.

**Configurazione iniziale e deploy**

- Senza una riga salvata nei Settings si usano `EA_ASSISTANT_PROVIDER` (default `gemini`), `GEMINI_MODEL` (default `gemini-3.8-flash`) e `GROQ_MODEL` (default `openai/gpt-oss-120b`). Il fallback tra fornitori parte sempre disattivato. Dopo il primo salvataggio, provider e modelli persistiti prevalgono sui default d'ambiente. Se il provider ritira un modello, aggiornare il suo identificativo nei Settings senza rilascio; `llama-3.3-70b-versatile` e stato ritirato per gli account free/developer il 16 agosto 2026 (https://console.groq.com/docs/deprecations).
- `GEMINI_API_KEY` e `GROQ_API_KEY` restano nei secret del backend, mai nel database o nel frontend. Nei valori Helm DEV/UAT/PROD Groq usa il secret Key Vault **`qa-centralhub-groq-api-key`**: va creato in ciascun ambiente prima di distribuire quei valori. L'aggiunta o rotazione di una chiave richiede il normale aggiornamento dei secret/processi; il cambio provider/modello no.
- Applicare la migration 0024 prima di avviare questa versione. Nessun dato di configurazione viene creato durante una semplice lettura.
- Il frontend limita la pagina ai superadmin, ma **le API non implementano ancora autenticazione/autorizzazione backend**, rinviate esplicitamente per questo lavoro. L'SSO Google del frontend non protegge le chiamate dirette al backend: non esporre questi endpoint a reti non fidate.

**Fallback opzionale**

Un 429 di Groq indica un limite di richieste o token: se il provider invia `Retry-After`,
la risposta di errore mostra il tempo di attesa in secondi, senza tentativi immediati.
Le quote esatte dipendono dall'organizzazione: https://console.groq.com/settings/limits.
Una singola domanda di Pagoda puo richiedere piu chiamate al modello, fino al limite di 8 passi,
e ogni passo reinvia prompt, strumenti e cronologia. Un 503/504 Gemini indica invece
indisponibilita o timeout, non prova che il modello non esista o sia utilizzabile in quel momento.

Groq riceve inoltre istruzioni specifiche per mantenere testo descrittivo e riferimenti
cliccabili insieme: `[[id]]` sostituisce solo il nome, non la spiegazione della relazione.
Una dipendenza e descritta come impatto potenziale, non come guasto certo.
Il prompt include esempi di riferimenti `[[id]]` corretti
e formati da evitare, a ogni passo del ciclo. Gli esempi non sono dati del grafo:
gli ID devono provenire dagli strumenti. Questo rafforza il prompt, ma non garantisce
la conformita del modello; i pulsanti degli elementi evidenziati restano una protezione UI.

Se abilitato, dopo errori temporanei (429, 500, 502, 503, 504 o problemi di trasporto) e tentativi limitati, si prova una sola volta l'altro provider. Richiede entrambe le chiavi. La nuova analisi riparte dai messaggi originali e dal contesto: non si trasferiscono chiamate interne o firme Gemini, né risultati parziali della prima esecuzione. Non si effettua fallback per errori di autenticazione/configurazione o risposte Groq non valide. Domande e risultati degli strumenti possono quindi essere inviati a entrambi i fornitori: verificare le policy aziendali prima dell'attivazione. Gemini mantiene anche il fallback fra modelli in `GEMINI_FALLBACK_MODELS`; questo avviene prima dell'eventuale passaggio a Groq.

Come risponde l'assistente (`chat()` in `assistant.py`):

1. il frontend invia gli ultimi messaggi (al massimo 12, `MAX_HISTORY`) e il contesto (`view`, `node_id`), che diventa una riga in coda al prompt di sistema;
2. il prompt di sistema fissa le regole: usare solo i dati degli strumenti, cercare l'id con `cerca_nodi` prima di parlare di un elemento, citare i nodi come `[[id]]`, chiamare `evidenzia` prima della risposta finale;
3. ciclo modello ↔ strumenti, al massimo 8 passi (`MAX_STEPS`): il modello restituisce una o più chiamate di funzione, il backend le esegue sul `GraphIndex` in memoria e rimanda il risultato in JSON; quando il modello non chiede più strumenti, il suo testo è la risposta;
4. controllo finale: ogni `[[id]]` citato viene cercato nel grafo; se esiste diventa un collegamento e si aggiunge ai nodi evidenziati, se non esiste resta testo semplice. La risposta contiene `answer`, `highlight` (al massimo 40 id), `labels`, `steps`, `provider`, `model` effettivo e `fallback_used`.

Il modello non ha accesso al database e non scrive nulla: vede solo i risultati degli strumenti. Non c'è memoria tra una conversazione e l'altra. Con Gemini i risultati delle funzioni sono inviati con ruolo `user` e il contenuto originale del modello viene ripassato per conservare le `thought_signature`; il modello che ha risposto per primo resta quello dei passi successivi della singola richiesta. Groq usa l'API Chat Completions compatibile OpenAI via `httpx`, con schemi JSON normalizzati e `tool_call_id` per ogni risultato, anche con chiamate multiple nello stesso turno. Il formato del ciclo resta neutro (`ChatModel`).

#### Live: esiti dei test sulla mappa

`GET /live?env=DEV&days=7` legge le run automatiche già salvate nel Hub (`qachub.test_runs`, NRT, TAS, CI…) e per ogni `test_object` restituisce l'ultimo esito, lo storico e il pass rate. Il `test_object` si collega ai componenti tramite i segnali QA della mappa (suite NRT e suite centrali, anche per suffisso: `ecommerce-cdc` → `api/ecommerce-cdc`), oppure al componente o prodotto con lo stesso nome; quelli non collegati sono restituiti in `unmapped` (`app/services/ea/live.py`). Per provarlo in locale:

```bash
uv run python -m scripts.ea_live_demo            # 7 giorni di run demo in DEV (suite TAS con test_origin=TAS, le altre ea-live-demo come run NRT; tutte con gli scenari)
uv run python -m scripts.ea_live_demo --clear    # le rimuove
```

#### Flussi di pagamento

`GET /flows` serve i flussi di pagamento passo per passo, dai casi d'uso delle SANP 3.12.0 (avviso presso PSP, frontend dell'Ente, Checkout, App IO, Rendicontazione) sui nodi reali della mappa. La sequenza dei passi non è nel codice: è una bozza curata dalle SANP in `app/services/ea/flows.py`, servita con `validated = false`. Per ogni passo l'API dice se la mappa ha già il legame usato (`on_map`, con tipo e origine), così flussi e mappa si verificano a vicenda.

#### Data Lake

La sync legge anche i data contract di [`pagopa/pdnd-data-contracts`](https://github.com/pagopa/pdnd-data-contracts) (solo `src/data/pagopa`, formato datacontract.com 0.9.3) e li porta nella mappa (`app/services/ea/contracts.py`):

- ogni contratto diventa un nodo `dataset` con id `dc:<urn senza "urn:">`; il livello è ricavato dal server (`kafka` → ingestion, file `s3`/`csv` → export) o dal nome della tabella (`silver_*`, `gold_*`);
- le tabelle citate dai contratti ma senza un contratto proprio diventano dataset non contrattualizzati (`dl:<db.tabella>`);
- i legami `derives` (lineage tra dataset, dalle descrizioni e da `quality.dataset`) e `feeds` (verso i consumer: BI per le gold, MEF e Banca d'Italia dove dichiarati) sono applicati in automatico con `origin = contract`;
- i legami `produces` (componente → ingestion) non sono nei contratti: la sync li propone in Revisione confrontando il topic Event Hub con i componenti (`PRODUCER_RULES`, `origin = contract_rule`, con confidenza);
- il repo viene riletto solo se ha un push più recente dell'ultimo snapshot; se non è leggibile la run è `partial` e i dataset restano com'erano;
- un contratto rimosso genera una proposta di archiviazione; i legami verificati non più dichiarati diventano conflitti.

Correzioni manuali sui dataset (`PATCH /nodes/{id}`, conservate dalle sync successive; `null` torna al valore del contratto): `layer` (→ `attrs.layer_override`), `doc_url` (→ `attrs.doc_url_override`), `slack_url` (→ `attrs.slack_url_override`). Non segnano il dataset come verificato, quindi nome e descrizione continuano ad arrivare dal contratto.

Copertura Data Quality (`app/services/ea/dq_overlay.py`): i controlli del DQ Framework (`dq_control_instances`, esclusi gli eliminati) sono collegati ai dataset tramite `table_ref`; i controlli sulle tabelle bronze vanno all'ingestion che le alimenta (stesso nome senza prefisso di livello). `GET /kb` espone per ogni dataset `dq` (controlli) e `dqActive` (attivi); `GET /nodes/{id}` aggiunge `dq` con il riepilogo per dimensione, l'allineamento con i check del contratto e l'elenco dei controlli.

Il `GITHUB_TOKEN` deve poter leggere `pagopa/pdnd-data-contracts`.

#### Infrastruttura

La stessa sync legge il Terraform di `pagopa/pagopa-infra`, `pagopa/pagopa-infra-core` e `pagopa/pagopa-aws-infra` (`INFRA_REPOS` in `app/services/ea/infra/config.py`) e popola `ea_infra_resources` e `ea_infra_links` (`app/services/ea/infra/`):

- `parser.py` legge `.tf` e `env/*/terraform.tfvars` per stack (cartella), classifica ogni `resource`/`module` in un tipo logico (`TYPE_RULES`), valuta per ambiente `var.*`, `local.*`, interpolazioni e `format()` per ricavare il nome Azure e il `count` (es. alert solo prod); i blocchi di contorno (secret, access policy, named value...) sono solo contati;
- `resolve.py` abbina ogni `data` alla risorsa con stesso tipo Azure e nome nello stesso ambiente, in qualunque stack o repo (anche se creata da un modulo, `MODULE_AZURE_TYPES`): il link risultante è `inferred`; i riferimenti diretti sono `explicit`; `resource_group_name`, `subnet_id`, `namespace`... diventano il contenitore (`parent_id`). Alert → risorsa monitorata (`monitors`) e alert → action group (`notifies`) compongono la catena di monitoring;
- risorse, link e riepiloghi per repository sono applicati subito; i collegamenti risorsa → nodo della mappa (namespace → `ns-*`, API/Function con nome uguale a un componente) sono proposte in Revisione (entità `infra`); approvate valorizzano `ea_node_id`. Le risorse sparite diventano `removed`; un repo non leggibile tiene l'ultima foto e rende la run `partial`, uno non visibile al token viene saltato;
- subscription, GUID e IP non sono salvati (i tfvars non si conservano, le stringhe sono mascherate). `EA_INFRA_INCLUDE_NETWORK_DETAILS=true` aggiunge gli address prefix di VNet e subnet: lasciarlo spento finché il backend non verifica il JWT, perché la vista è visibile come il resto della mappa.

Endpoint: `GET /api/v1/ea/infra?env=prod|uat|dev` (risorse, link, alert, action group e canali dell'ambiente), `GET /api/v1/ea/infra/resources/{id}` (dettaglio con link entranti e uscenti); `GET /nodes/{id}` include `infra`, le risorse collegate al nodo.

#### Mappa APIM (tab "APIM")

Prodotti → API → servizio backend degli APIM dev/uat/prod, dal Terraform di `pagopa-infra` e delle cartelle `infra/` dei componenti, verificati sui values Helm e confrontati con la configurazione deployata. Design in `docs/ea-map/DESIGN-apim.md`; la logica viene dallo strumento `apim-map` di un collega. È una funzione separata: tabelle proprie (`ea_apim_*`, migrazione `0055`), codice in `app/services/ea/apim/`, nessuna scrittura sulle tabelle della EA Map.

- **Feature `ea_apim`**, spenta di default: finché è spenta gli endpoint rispondono 404, i job non fanno nulla e il frontend non mostra né la tab né la sezione nella scheda componente.
- **Job del codice** (`sync_ea_apim_code`, lunedì 05:17 UTC, lock 674): repo = `pagopa-infra` + componenti attivi della mappa; un repo si rilegge solo se ha push dopo lo snapshot o cambia `EXTRACTOR_VERSION`; i file chiesti da `templatefile()`/`file()` si scaricano in un secondo giro.
- **Job live** (`sync_ea_apim_live`, ogni giorno 05:47 UTC, lock 675): sola lettura ARM dei tre APIM con la workload identity. Attivo solo con `EA_APIM_LIVE_ENABLED=true` (istanza UAT) e `EA_APIM_LIVE_SUBSCRIPTIONS="dev=<id>,uat=<id>,prod=<id>"`; serve il ruolo Reader sui tre APIM. I named value segreti non vengono letti; un valore segreto nei dati blocca il salvataggio di quell'ambiente.
- **Dati sensibili**: IP sostituiti da `ip-<hash>` (HMAC con `ENCRYPTION_KEY`) e GUID mascherati prima del salvataggio.
- **Lettura**: codice e live sono uniti alla richiesta (differenze mai salvate); collegamento ai componenti tramite il repo dei values Helm o il repo che definisce l'API, area dal prodotto del componente.

Endpoint: `GET /api/v1/ea/apim?env=`, `GET /api/v1/ea/apim/components/{node_id}`, `GET /api/v1/ea/apim/runs`, `POST /api/v1/ea/apim/sync {"kind": "code"|"live"}`.

### Auth & RBAC

L'autenticazione (Google SSO) e l'enforcement dei permessi avvengono lato `qa-hub-frontend`; il backend espone i dati su cui si basa la RBAC e resta volutamente "open" (nessun middleware di auth sulle route API).

- **`roles`** (key, label, is_system, permissions JSON, updated_at) e **`users`** (con FK `role` → `roles.key`, default `"guest"`): tabelle introdotte dalla migration `0008`, che le seed con i 5 ruoli di sistema (`superadmin`, `qa_manager`, `qa_analyst`, `qa_engineer`, `guest`).
- **`app/core/permissions.py`**: `ACTION_CATALOG` definisce le 10 azioni RBAC (es. `view:bdd`, `manage:bdd`, `sync:trigger`, ...) raggruppate per categoria, `ACTION_KEYS` la lista delle chiavi, `EDITABLE_ROLES` i ruoli non di sistema editabili da `superadmin`, `compute_role_matrix` calcola la matrice ruolo→permessi.
- **`POST /api/v1/users/sync-login`**: chiamata dal frontend ad ogni login/refresh JWT — crea o aggiorna l'utente (email, nome, idp_sub) e restituisce ruolo e stato attivo.
- **`GET/PATCH /api/v1/users`**: lista utenti e aggiornamento ruolo/stato (`is_active`), usati dalla tab "Utenti" di `/settings/users`.
- **`GET /api/v1/roles`**: restituisce `RoleMatrixResponse` (catalogo azioni, ruoli, matrice permessi) usato da `usePermissions`/`useRoleMatrix` nel frontend.
- **`PATCH /api/v1/roles/{role}`**: aggiorna i permessi di un ruolo non di sistema (usato dalla tab "Ruoli & Permessi").

### Feature visibility

Il catalogo delle pagine controllabili vive in `app/core/features.py`; include le pagine operative, API Docs e Settings Gherkin. Gli override globali sono persistiti nella tabella `feature_visibility` introdotta dalla migration `0015`. Una feature senza override è abilitata per default, incluse le voci aggiunte in seguito al catalogo.

- `GET /api/v1/features`: restituisce catalogo, route, permesso RBAC associato e stato effettivo;
- `PATCH /api/v1/features/{feature_key}` con `{ "enabled": boolean }`: salva un override per l'ambiente corrente.

Il frontend richiede sia la feature abilitata sia il permesso RBAC del ruolo. In linea con l'architettura corrente, gli endpoint backend restano aperti; disabilitare API Docs nasconde il link dal portale, ma non blocca l'URL Swagger diretto.

### Docs HTML proxy

`GET /api/v1/docs/proxy?url=<url>` fetches the page server-side, converts GitHub blob URLs to raw.githubusercontent.com, injects `<base href>`, strips `X-Frame-Options`, and returns an `HTMLResponse`. Used to embed external HTML pages as iframes without CSP/CORS issues.

## Design reference

See `../design_handoff_qa_webportal/README.md` for the full spec and design system.
