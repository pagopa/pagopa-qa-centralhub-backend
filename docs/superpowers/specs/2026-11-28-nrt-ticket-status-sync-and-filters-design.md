# NRT ticket status sync and list filters — design

## Intent
In the NRT/TAS/QG run lists, each run can carry a product ticket and a QA ticket
(`test_runs.product_issue`, `qa_issue`) and the list shows their Jira status
(`product_issue_status`, `qa_issue_status`). The status is written once, when the user
links the ticket (the frontend reads it from Jira on blur and saves it). Nothing refreshes it
afterwards (`app/tasks/sync_jira.py` is an empty TODO), so a ticket moved to Done in Jira keeps
showing its old status. QA also want to filter the list by outcome and by ticket status.

## Goals
- Ticket statuses are refreshed from Jira every 30 minutes and on demand from the list's refresh button.
- The list can be filtered by outcome (`revision_result`) and by ticket status.

## Non-goals
- No new columns, no migration, no change to how a status is first stored on link.
- No filter that targets only the product or only the QA ticket.
- No change to the Test Lifecycle Jira refresh (`refresh_jira`), which is a separate feature.

## Decisions
- **Ticket-status filter matches either ticket**: a run matches when `product_issue_status` OR
  `qa_issue_status` equals the chosen status (case-insensitive). "Tutti" applies no filter.
- **Outcome filter** values are the `RevisionResultEnum` ones: `OK`, `KO`, `PENDING`.
- **Filters are server-side** query params of `GET /test-metrics/nrts` (the list is paginated,
  20 per page), applied to both the page query and the count query. Changing a filter resets to page 1.
- **Two PRs, in this order:** (1) ticket status sync (backend + refresh button), (2) filters (backend + UI).

## Part 1 — status sync design
- Service `app/services/nrt_ticket_status.py`: `refresh_ticket_statuses(db, client) -> {"checked": int, "updated": int}`.
  Scope = runs of the list window (`NRT_LIST_WINDOW_DAYS`, 30 days, same predicate as `get_nrts`) with at
  least one ticket, any origin. Keys are normalised (trim, upper-case) and only those matching
  `^[A-Z][A-Z0-9]+-\d+$` are sent to Jira (legacy rows may hold free text). Distinct keys are fetched in chunks
  of 50 with one JQL `key in (...)` each, using `JiraClient.get_issues_by_jql`. If a chunk fails with an HTTP 400
  (a key of a missing/forbidden project fails the whole JQL), the chunk is split in halves recursively until the bad
  key is isolated and skipped; any other HTTP error aborts the refresh. The DB transaction is released before
  calling Jira. Keys Jira does not return keep their stored status. A status column is
  updated only when the new name differs, with an UPDATE guarded by the ticket read earlier (`issue = :read_value`),
  so a ticket the user changed during the Jira call is not overwritten; one commit at the end.
- Celery task `app.tasks.sync_nrt_ticket_status.refresh_nrt_ticket_status`, beat entry
  `refresh-nrt-ticket-status`, interval `settings.nrt_ticket_refresh_interval_s = 1800.0`, `expires` = interval.
  Skips with `{"status": "not_configured"}` when Jira credentials are missing. The module must be imported in
  `app/tasks/__init__.py` and `schedule.py` or the worker never registers it.
- Endpoint `POST /api/v1/test-metrics/nrts/ticket-status/refresh` → `{"checked", "updated"}`; 503 when Jira is not
  configured, 502 when Jira cannot be reached (same as `jira._require_client`). Runs the service inline (one JQL per 50 keys: fast), no Celery
  round trip. Idempotent, so concurrent runs are harmless and no advisory lock is needed.
- Additive API: the frontend ignores a failure of the refresh and still refetches the list, so deploy order
  does not matter. Regenerate the OpenAPI (`openapi/`) after adding the endpoint.
- Frontend `OriginNrtsPage.handleRefresh`: call the refresh endpoint first, then refetch list and suites. The
  button already drops unsaved local edits; that stays.

## Part 2 — filters design (planned after Part 1 ships)
- Backend: optional `revision_result: RevisionResultEnum | None` and `ticket_status: str | None` on `get_nrts`
  (service + endpoint), shared predicate for page and count queries.
- Frontend: two selects next to the suite filter ("Tutti gli esiti" / OK / KO / PENDING; "Tutti gli stati ticket"
  / Backlog / In Progress / In Review / Done), added to the `useNrts` params and query key, page reset on change.

## Left to the builder
Exact names of helpers and test layout (follow `test_flaky_service.py` for DB tests and
`test_flaky_task.py` for task tests). Run `ruff`, `mypy` and `pytest` before proposing a commit.
