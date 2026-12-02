# NRT ticket status sync Implementation Plan (Part 1)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (chosen: native, inline). Steps use checkbox (`- [ ]`) syntax.

**Goal:** Refresh `product_issue_status` / `qa_issue_status` of listed runs from Jira every 30 minutes and on demand from the list's refresh button.

**Architecture:** One service function does the refresh (used by a Celery beat task and a POST endpoint). The frontend refresh button calls the endpoint, then refetches the list.

**Tech Stack:** FastAPI, SQLAlchemy async, Celery beat, httpx `JiraClient`; Next.js/React Query/Vitest in the frontend.

**Spec:** `docs/superpowers/specs/2026-11-28-nrt-ticket-status-sync-and-filters-design.md`

## Global Constraints

- No migration, no new columns. API change is additive; regenerate OpenAPI after the endpoint.
- Run window = `NRT_LIST_WINDOW_DAYS` (30) via `_list_window_start()` in `app/services/test_metrics.py`.
- Key regex `^[A-Z][A-Z0-9]+-\d+$` after trim + upper; chunk size 50; interval setting `nrt_ticket_refresh_interval_s = 1800.0`.
- New task module imported in `app/tasks/__init__.py` and `app/tasks/schedule.py`.
- Code, comments, logs, commits in English. No commit without the user's confirmation.

## Review Focus

- Free-text / lowercase / padded legacy keys: only valid keys reach Jira; padded ones still match their rows.
- A key of a missing project makes the whole JQL return 400: other keys of the chunk must still be refreshed.
- Key not returned by Jira: stored status untouched. Unchanged status: no write.
- Jira not configured: task returns `not_configured`, endpoint answers 503.
- Frontend: refresh failure must not block the list refetch.

---

### Task 1: Refresh service

**Files:**
- Create: `app/services/nrt_ticket_status.py`
- Test: `tests/test_nrt_ticket_status.py` (DB tests, follow `tests/test_flaky_service.py` Seed/TestSession pattern)

**Interfaces:**
- Produces: `async def refresh_ticket_statuses(db: AsyncSession, client: JiraClient) -> dict[str, int]` returning `{"checked": <distinct valid keys>, "updated": <status values written>}`; `def normalize_issue_key(value: str | None) -> str | None`.
- Consumes: `JiraClient.get_issues_by_jql(jql) -> list[dict]` (each issue has `key` and `fields.status.name`), `JiraClient.get_issue(key) -> dict` (same shape), `test_metrics._list_window_start()`.

- [ ] **Step 1: Write failing tests** (client is a fake with `get_issues_by_jql`/`get_issue` AsyncMocks):
  - `normalize_issue_key`: `" pq-825 "`→`"PQ-825"`, `"hello"`/`""`/`None`/`"PQ-"`→`None`.
  - updates both product and QA statuses of in-window runs; returns `{"checked": 2, "updated": 2}`.
  - a run older than the window and a run without tickets are untouched; Jira is queried only with in-window keys.
  - unchanged status → not counted in `updated`; key missing from Jira response → stored status kept.
  - legacy `" pq-825 "` row is updated (matched after normalisation); `"hello"` never sent to Jira.
  - >50 keys → multiple `get_issues_by_jql` calls of ≤50 keys each.
  - `get_issues_by_jql` raising `httpx.HTTPStatusError` with 400 → falls back to `get_issue` per key; a key whose `get_issue` raises is skipped, the others updated.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_nrt_ticket_status.py -q` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement** per the spec (select `id, product_issue, qa_issue` in window with any ticket; build `key→name` map; compute changes in Python; `update(TestRun)` with a value list; single commit).
- [ ] **Step 4: Run** the same command — Expected: PASS.

### Task 2: Setting, Celery task and beat entry

**Files:**
- Modify: `app/config.py` (add `nrt_ticket_refresh_interval_s: float = 1800.0` near `tl_jira_refresh_interval_s`), `.env.example` only if other intervals are listed there
- Create: `app/tasks/sync_nrt_ticket_status.py`
- Modify: `app/tasks/__init__.py`, `app/tasks/schedule.py`
- Test: `tests/test_nrt_ticket_status_task.py` (follow `tests/test_flaky_task.py`)

**Interfaces:**
- Consumes: `refresh_ticket_statuses`, `JiraClient`.
- Produces: celery task `app.tasks.sync_nrt_ticket_status.refresh_nrt_ticket_status() -> dict[str, Any]`; `_async_refresh()` returns `{"status": "ok", "checked": n, "updated": m}`, `{"status": "not_configured"}` without Jira credentials, `{"status": "error"}` on unexpected failure (logged).

- [ ] **Step 1: Write failing tests:** ok path (service mocked, assert result dict), not-configured path (settings without token → service not called), error path (service raises → `{"status": "error"}`), and the beat entry `refresh-nrt-ticket-status` exists with the task name and `settings.nrt_ticket_refresh_interval_s`.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_nrt_ticket_status_task.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** the task (pattern of `sync_test_lifecycle_jira.py`), register imports and beat entry.
- [ ] **Step 4: Run** the same command — Expected: PASS.

### Task 3: Refresh endpoint and OpenAPI

**Files:**
- Modify: `app/api/v1/test_metrics.py` (add `POST /nrts/ticket-status/refresh`), `app/schemas/test_metrics.py` (`TicketStatusRefreshOut{checked:int, updated:int}`), `openapi/qa-hub-be.json` (regenerated)
- Test: `tests/test_nrt_ticket_status_api.py` (follow `tests/test_tl_nrt_api.py` client/dependency override style)

**Interfaces:**
- Consumes: `refresh_ticket_statuses`, `JiraClient`.
- Produces: `POST /api/v1/test-metrics/nrts/ticket-status/refresh` → 200 `TicketStatusRefreshOut`; 503 `{"detail": "Jira not configured"}` when `settings.jira_api_token` is empty.

- [ ] **Step 1: Write failing tests:** 200 with mocked service result; 503 when Jira is not configured and the service is not called.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_nrt_ticket_status_api.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** the endpoint; regenerate OpenAPI with `uv run --extra dev python -m scripts.generate_openapi --apim-compatible`.
- [ ] **Step 4: Run** the new tests, then `.venv/bin/ruff check app tests`, `.venv/bin/mypy app`, `.venv/bin/pytest -q` — Expected: all pass.

### Task 4: Frontend refresh button (repo `pagopa-qa-centralhub-frontend`, branch `feat/nrt-ticket-status-refresh`)

**Files:**
- Modify: `src/hooks/useNrts.ts` (add `useRefreshTicketStatuses`), `src/components/nrts/OriginNrtsPage.tsx` (`handleRefresh`)
- Test: `src/components/nrts/OriginNrtsPage.test.tsx`

**Interfaces:**
- Produces: `useRefreshTicketStatuses(): UseMutationResult<{checked: number; updated: number}, Error, void>` calling `POST /api/v1/test-metrics/nrts/ticket-status/refresh`.

- [ ] **Step 1: Write failing tests:** pressing "Aggiorna elenco" calls the refresh endpoint and then refetches the list; when the refresh rejects, the list is still refetched.
- [ ] **Step 2: Run** `npx vitest run src/components/nrts/OriginNrtsPage.test.tsx` — Expected: new tests FAIL.
- [ ] **Step 3: Implement:** `handleRefresh` awaits `mutateAsync().catch(() => undefined)` then `Promise.all([refetchNrts(), refetchSuites()])`; the button is disabled/spinning while the mutation is pending.
- [ ] **Step 4: Run** the same command, then `npm run lint && npx tsc --noEmit && npm test` — Expected: all pass.
- [ ] **Step 5:** Report results and ask for confirmation before any commit.
