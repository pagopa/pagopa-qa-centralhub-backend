# Status Page item refresh — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let any user, guests included, refresh the versions of one application or one product
of the Status Page in a couple of seconds.

**Architecture:** Two synchronous endpoints reuse the sync's readers and `apply_reading` on a
subset of applications, under advisory lock 671 taken in shared mode (the full sync keeps it
exclusive and now waits briefly for it), plus a row lock per application and a 30 s cooldown.
The frontend adds a gated ↻ button per row and per product that puts the returned rows in the
status query cache.

**Tech Stack:** FastAPI, SQLAlchemy 2 async, Postgres advisory locks, pytest (local Postgres);
Next.js 16, React 19, TanStack Query, vitest + Testing Library, pnpm.

**Spec:** `docs/superpowers/specs/2026-12-07-status-page-item-refresh-design.md` (backend repo).

**Repos:** backend `/Users/andrea.ferracci/projects/pagopa-qa-centralhub-backend`, branch
`feature/status-page-item-refresh` (exists); frontend
`/Users/andrea.ferracci/projects/pagopa-qa-centralhub-frontend`, branch
`feature/status-page-item-refresh` (create from an up-to-date `main` in Task 4).

**Prerequisite:** the backend service tests need the local Postgres (`docker compose up -d`;
Docker is Rancher Desktop on this machine). If it cannot be started, say so in the report and
run the tests that need no database.

## Global Constraints

- Everything written to the repos is in English; UI copy is Italian.
- Conventional Commits, no AI attribution trailers. Commit only if the controller authorized it.
- Backend: `uv run --extra dev ruff check` / `ruff format --check` / `mypy` clean on changed
  files; frontend: `pnpm test`, `pnpm lint` (0 errors), `pnpm tsc --noEmit`.
- Cooldown is exactly **30 s**, judged on the application's REPO `checked_at`.
- `409` detail is exactly `"Sincronizzazione in corso, riprova tra poco"`.
- Permission key `refresh:status_page`, label `"Status Page: aggiorna applicazione o prodotto"`,
  category `"Release Status"`, default `true` for qa_manager, qa_analyst, qa_engineer, guest.
- Hidden applications (own flag or product flag) are never read nor returned by a refresh.
- `sp_sync_status` is never written by a refresh.
- No new dependency, no CI/infra change, no migration.

## Review Focus

1. A refresh while the full sync is in its read phase → `409`, nothing written (no fake
   rollback event when the sync applies its older readings).
2. Two refreshes of the same application at once → one reads, the other waits and gets the
   stored state with no second read.
3. A beat sync starting while a refresh holds the shared lock → it waits and runs, it does not
   skip.
4. A `MANUAL` application refreshed → only REPO is read, its manual env values are untouched.
5. A read failing during a refresh → `200`, that cell in error, other cells updated.

---

### Task 1: Share the read/apply code and let the full sync wait for refreshes

**Files:**
- Modify: `app/services/status_page_sync.py`
- Test: `tests/test_status_page_sync.py`

**Interfaces:**
- Produces:
  - `async def _apply_readings(db: AsyncSession, applications: list[SpApplication], readings: list[tuple[SpApplication, Reading]], checked_at: datetime) -> ApplyOutcome`
    where `@dataclass class ApplyOutcome: reads_failed: int; errors: list[str]; events: int`.
    It holds the loop now inside `_run_locked` (load states of the given ids, `apply_reading`,
    add new states and events, count failures, first `MAX_ERRORS` errors). No commit.
  - `SYNC_LOCK_WAIT_S = 10.0`: in `run_sync`, the exclusive `pg_try_advisory_lock` is retried
    every 0.5 s for up to `SYNC_LOCK_WAIT_S` before skipping as today.
  - `_read_all` is reused unchanged.

- [ ] **Step 1: Write the failing test** `test_run_sync_waits_for_a_shared_holder`: on a separate
  connection take `pg_advisory_lock_shared(671)`, start `run_sync` (patched sources, as in
  `_patch_sources`), release the shared lock after 1 s, assert the sync ended `OK` (not
  skipped) and states were written. Use `monkeypatch` to set `SYNC_LOCK_WAIT_S = 3`.
- [ ] **Step 2: Run it**, expect FAIL (the sync skips).
  `uv run --extra dev pytest tests/test_status_page_sync.py -k waits -v`
- [ ] **Step 3: Implement** the wait loop and extract `_apply_readings`; `_run_locked` calls it
  and keeps its own `sp_sync_status` handling.
- [ ] **Step 4: Run** `uv run --extra dev pytest tests/test_status_page_sync.py -v`: all pass
  (existing tests prove the extraction changed nothing).
- [ ] **Step 5: Commit** `refactor: share status page reading code and wait briefly for the sync lock`

### Task 2: Refresh service

**Files:**
- Create: `app/services/status_page_refresh.py`
- Modify: `app/services/status_page.py` (rows for a subset)
- Test: `tests/test_status_page_refresh.py`

**Interfaces:**
- Consumes: `_read_all`, `_apply_readings`, `SYNC_LOCK_ID`, `StatusPageSyncInProgressError`
  (Task 1 / existing).
- Produces:
  - `REFRESH_COOLDOWN = timedelta(seconds=30)`
  - `class RefreshNotFoundError(Exception)`
  - `@dataclass class RefreshResult: rows: list[ApplicationRowOut]; read: int; skipped: int; events: int`
  - `async def refresh_application(db: AsyncSession, application_id: uuid.UUID, *, requested_by: str) -> RefreshResult`
    — `RefreshNotFoundError` if missing or hidden (own or product flag).
  - `async def refresh_product(db: AsyncSession, product_id: uuid.UUID, *, requested_by: str) -> RefreshResult`
    — `RefreshNotFoundError` if the product is missing; a hidden product gives no rows; hidden
    applications are left out.
  - Both raise `StatusPageSyncInProgressError` when `pg_try_advisory_lock_shared(671)` fails.
  - In `status_page.py`: `_load_all(db, application_ids: set[uuid.UUID] | None = None)` filters
    pairs, states and stacks to those ids when given; new
    `async def get_rows(db: AsyncSession, application_ids: set[uuid.UUID]) -> list[ApplicationRowOut]`
    builds the rows exactly as `get_status` does, sorted by name.
- Flow (one helper shared by both): take the shared lock on a separate connection (as `run_sync`
  does); `SELECT … FOR UPDATE` the visible applications ordered by id; keep those whose REPO
  `checked_at` is missing or older than `REFRESH_COOLDOWN`; `_read_all` them; `_apply_readings`;
  commit; release the lock in `finally`; then `get_rows`. Log `status_page_refresh` with
  `requested_by`, ids, `read`, `skipped`, `events`.

- [ ] **Step 1: Write the failing tests** (fixtures like `catalog` in `test_status_page_sync.py`,
  sources patched like `_patch_sources`):
  - `test_refresh_application_reads_and_returns_the_row`: versions `1.0.0` on all targets →
    `read == 1`, `rows[0].envs["UAT"].version == "1.0.0"`, baseline events created.
  - `test_refresh_within_cooldown_does_not_read`: second refresh right after → `read == 0`,
    `skipped == 1`, `read_repo` not awaited again, same row returned.
  - `test_refresh_after_cooldown_reads_again`: set REPO `checked_at` to now − 31 s → `read == 1`.
  - `test_refresh_during_full_sync_is_refused`: hold `pg_advisory_lock(671)` on another
    connection → `StatusPageSyncInProgressError`, no state written.
  - `test_concurrent_refresh_of_same_application_reads_once`: two `asyncio.gather` refreshes with
    a slowed `read_repo` → `read_repo` awaited once per target, both results have one row.
  - `test_refresh_manual_application_reads_repo_only`: `version_source="MANUAL"` with manual
    UAT value → `read_env` not awaited, UAT value unchanged.
  - `test_refresh_keeps_failed_cell`: UAT read fails → row returned, `envs["UAT"].read_status == "ERROR"`, DEV updated.
  - `test_refresh_product_skips_hidden_and_cooled`: product with 3 apps, one hidden, one read
    10 s ago → `read == 1`, `skipped == 1`, 2 rows, hidden one absent.
  - `test_refresh_unknown_or_hidden_application_not_found`: random id and a hidden app →
    `RefreshNotFoundError`.
  - `test_refresh_does_not_touch_sync_status`: `sp_sync_status` row unchanged.
- [ ] **Step 2: Run** `uv run --extra dev pytest tests/test_status_page_refresh.py -v`, expect FAIL (module missing).
- [ ] **Step 3: Implement** `status_page_refresh.py` and the `status_page.py` changes.
- [ ] **Step 4: Run** the new tests plus `tests/test_status_page_service.py` (the `get_status`
  query-count bound must not change): all pass.
- [ ] **Step 5: Commit** `feat: refresh one status page application or product`

### Task 3: Endpoints, permission, OpenAPI, README

**Files:**
- Modify: `app/api/v1/releases.py`, `app/core/permissions.py`, `openapi/qa-hub-be.json`, `README.md`
- Test: `tests/test_status_page_api.py`, `tests/test_permissions_catalog.py`

**Interfaces:**
- Consumes: `refresh_application`, `refresh_product`, `RefreshNotFoundError`,
  `StatusPageSyncInProgressError`; `_enqueue_enrichment` from `app/tasks/sync_status_page.py`.
- Produces:
  - `POST /api/v1/releases/applications/{application_id}/refresh` and
    `POST /api/v1/releases/products/{product_id}/refresh`, body `ManualSyncIn`,
    `response_model=list[ApplicationRowOut]`, `200`; `404` on `RefreshNotFoundError`;
    `409` with the exact detail from Global Constraints. When `result.events > 0`, call
    `_enqueue_enrichment()` (it already swallows errors).
  - Catalog entry `refresh:status_page` right after `manage:status_page`, values from Global
    Constraints.

- [ ] **Step 1: Write the failing tests** (service patched, like the existing API tests):
  - `test_refresh_application_endpoint` → 200, body is the rows; enrichment enqueued when
    `events > 0`, not when `0`.
  - `test_refresh_product_endpoint` → 200.
  - `test_refresh_not_found` → 404; `test_refresh_during_sync` → 409 with the exact detail.
  - In `test_permissions_catalog.py`: `refresh:status_page` exists with guest `True`.
- [ ] **Step 2: Run** them, expect FAIL.
- [ ] **Step 3: Implement** endpoints and permission; regenerate the OpenAPI with
  `uv run --extra dev python -m scripts.generate_openapi --apim-compatible`; add one README
  bullet under "Release Status" ("**Targeted refresh**": the two endpoints, the four outcomes,
  the shared lock, the `refresh:status_page` permission open to guests).
- [ ] **Step 4: Run** `uv run --extra dev pytest tests/test_status_page_api.py tests/test_permissions_catalog.py -v` plus ruff/mypy on changed files.
- [ ] **Step 5: Commit** `feat: expose the status page refresh endpoints and permission`

### Task 4: Frontend refresh buttons

**Files:**
- Modify: `src/hooks/useReleaseStatus.ts`, `src/components/release-status/ApplicationRow.tsx`,
  `src/components/release-status/ProductGroup.tsx`, `src/app/(portal)/releases/page.tsx`
- Create: `src/components/release-status/RefreshButton.tsx`, `src/components/release-status/RefreshButton.test.tsx`
- Test: `src/app/(portal)/releases/page.test.tsx`

**Interfaces:**
- Consumes: the two endpoints (Task 3), `ApplicationRow` type, `ApiError` (`status`) from `src/lib/api.ts`.
- Produces:
  - `useRefreshApplication()` and `useRefreshProduct()` mutations (`POST` with `{ user }`, like
    `useTriggerReleaseSync`). On success they replace the returned rows, matched by `id`, in the
    `[...releaseStatusQueryKey, "status"]` cache (via `setQueryData`), then invalidate
    `"summary"` and `["application", id]` for each returned row.
  - `RefreshButton({ label, onRefresh, pending, disabledReason }: { label: string; onRefresh: () => void; pending: boolean; disabledReason: string | null })`:
    icon button (`RefreshCw`, spinning while `pending`), `aria-label={label}`, tooltip = `label`
    or `disabledReason`, disabled when `pending` or `disabledReason`, click stops propagation.
  - `ApplicationRow` and `ProductGroup` get an optional `syncInProgress?: boolean` prop
    (from `useReleaseSyncStatus().data?.in_progress` in `page.tsx`).
- Placement: in `ApplicationRow` as the last item of the LINK cell; in `ProductGroup` as a
  sibling right of the header toggle button (never inside it: no nested buttons). Both wrapped
  in `<Gate action="refresh:status_page">`.
- Copy: labels `"Aggiorna versioni"` (row) and `"Aggiorna versioni del prodotto"` (product);
  disabled/409 message `"Sincronizzazione in corso, riprova tra poco"`; other errors
  `"Aggiornamento non riuscito"`. Show errors with the toast or inline-message pattern the
  releases page already uses (read `page.tsx` first; if none exists, a small inline
  `role="status"` text next to the button that clears after 5 s).

- [ ] **Step 1: Write the failing tests:**
  - `RefreshButton.test.tsx`: renders with the label; click calls `onRefresh` and does not
    bubble; disabled and tooltip shows `disabledReason` when given; spinner class while `pending`.
  - `page.test.tsx`: with `refresh:status_page` the row and product buttons are present;
    without it they are absent; clicking the row button posts to
    `/api/v1/releases/applications/<id>/refresh` and the returned version replaces the old one
    in the grid; a `409` shows "Sincronizzazione in corso, riprova tra poco"; buttons are
    disabled while `sync-status.in_progress` is true; the click does not open the detail sheet.
- [ ] **Step 2: Run** `pnpm vitest run src/components/release-status "src/app/(portal)/releases"`, expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pnpm test`, `pnpm lint`, `pnpm tsc --noEmit`: all clean.
- [ ] **Step 5: Commit** `feat: refresh one application or product from the status page`
