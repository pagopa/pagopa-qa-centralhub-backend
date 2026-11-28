# NRT list filters Implementation Plan (Part 2)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (native, inline). Steps use checkbox (`- [ ]`) syntax.

**Goal:** Filter the NRT/TAS/QG run list by outcome and by ticket status, server-side.

**Architecture:** `get_nrts` gets two optional filters applied to both the page query and the count query; `GET /nrts` exposes them as query params; two selects in the list toolbar pass them through `useNrts` and reset the page.

**Tech Stack:** FastAPI, SQLAlchemy async; Next.js, React Query, Vitest.

**Spec:** `docs/superpowers/specs/2026-11-28-nrt-ticket-status-sync-and-filters-design.md` (Part 2)

## Global Constraints

- Ticket-status filter matches when `product_issue_status` OR `qa_issue_status` equals the value, case-insensitive. "Tutti" = no param.
- Outcome values: `OK`, `KO`, `PENDING` (`RevisionResultEnum`); in the Quality Gate list the same values are labelled GO / NOGO / PENDING (`QG_REVISION_RESULT_OPTIONS`).
- Ticket status options: Backlog, In Progress, In Review, Done.
- Additive API: both params optional. Changing a filter resets to page 1.
- Code, comments, commits in English; no commit without the user's confirmation.

## Review Focus

- Count query and page query must agree under every filter combination (pagination "1 / N").
- A filter with no match returns the existing 404 "No NRTs found": the frontend already treats it as an empty list.
- Ticket status filter ignores runs without tickets, and matches either ticket.
- Filter + suite + origin combine; page resets to 1 on any filter change.

---

### Task 1: Backend filters

**Files:**
- Modify: `app/services/test_metrics.py` (`get_nrts`), `app/api/v1/test_metrics.py` (`get_nrts` endpoint), `openapi/qa-hub-be.json` (regenerated)
- Test: `tests/test_nrt_list_filters.py` (DB tests; reuse `Seed`/`db`/`seed` from `tests/test_nrt_ticket_status.py`, extending `Seed.run` with `revision_result`)

**Interfaces:**
- Produces: `get_nrts(db, test_object, origin, page=1, size=20, revision_result: RevisionResultEnum | None = None, ticket_status: str | None = None)`; `GET /api/v1/test-metrics/nrts?revision_result=OK|KO|PENDING&ticket_status=<text>`.

- [ ] **Step 1: Write failing tests** (call the service with a unique `test_object`): outcome filter returns only that outcome and `total` matches; ticket status matches product only, QA only, either, case-insensitively (`"done"` matches `"Done"`); runs without tickets never match; combined outcome + ticket status; pagination `size=1` keeps `total` consistent with the filter; endpoint passes both params to the service (`patch.object`) and rejects an unknown `revision_result` with 422.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_nrt_list_filters.py -q -p no:logging` — Expected: FAIL.
- [ ] **Step 3: Implement** by building the shared `where` conditions once and applying them to both statements.
- [ ] **Step 4: Run** the new tests, `.venv/bin/ruff check` on touched files, `.venv/bin/mypy app` (no new errors vs 228 baseline), regenerate OpenAPI with `uv run --extra dev python -m scripts.generate_openapi --apim-compatible`.

### Task 2: Frontend filters (repo `pagopa-qa-centralhub-frontend`)

**Files:**
- Modify: `src/hooks/useNrts.ts` (`useNrts` params + query key), `src/components/nrts/OriginNrtsPage.tsx` (state, selects, page reset), `src/utils/nrtsCostants.ts` (`NRT_TICKET_STATUS_FILTER_OPTIONS`)
- Test: `src/components/nrts/OriginNrtsPage.test.tsx`, `src/hooks/useNrts.test.ts` if a hook test exists (else cover via the page test)

**Interfaces:**
- Produces: `useNrts({ ..., revision_result?: string, ticket_status?: string })` adding the query params only when set; selects labelled "Filtra per esito" and "Filtra per stato ticket".

- [ ] **Step 1: Write failing tests:** selecting an outcome calls `useNrts` with `revision_result` and page 1; selecting a ticket status passes `ticket_status`; "Tutti" removes the param; the Quality Gate page shows GO/NOGO labels with the same values; changing a filter while on page 3 resets to page 1.
- [ ] **Step 2: Run** `npx vitest run src/components/nrts/OriginNrtsPage.test.tsx` — Expected: new tests FAIL.
- [ ] **Step 3: Implement** the selects in the list toolbar next to the suite filter (`SELECT_CLASS`).
- [ ] **Step 4: Run** `npm run lint && npx tsc --noEmit && npm test` — Expected: all pass.
- [ ] **Step 5:** Report results and ask for confirmation before any commit.
