# Status Page: refresh of one application or one product — design

## Intent

Development teams use the Status Page during their releases and need to see a new version as
soon as it is deployed. They sign in as `guest`, and "Sincronizza ora" is gated by the generic
`sync:trigger` permission, which guests do not have; that permission also gates the syncs of
SANP Health, GPD Positions, PSP Fees, EA Map and the catalog, so opening it to guests is not
an option. Without it, they wait for the automatic sync (every 15 minutes).

We add a targeted refresh: one application (a grid row) or one product (a group of rows),
available to every role, guests included.

## Goals, non-goals, anti-goals

- **Goals:** refresh one application or one product in a couple of seconds, with the updated
  row(s) shown right away; open it to guests through a dedicated permission.
- **Non-goals:** "Sincronizza ora" and `sync:trigger` do not change. No backend permission
  enforcement (the hub enforces permissions in the frontend only, as for every other module).
- **Anti-goals:** a refresh must never corrupt the history (no fake rollback events), never
  block or skip the full sync for long, and never be usable to hammer GitHub or the `/info`
  endpoints.

## Approaches

1. **Synchronous refresh in the request (chosen).** The endpoint reads the versions, applies
   them and returns the updated rows. One application is 4 reads (REPO on GitHub, `/info` for
   DEV, UAT, PROD), a couple of seconds; a product is the same for its applications, run
   concurrently.
2. **Celery task scoped to the selected applications**, like the full sync, with the frontend
   polling for completion. Rejected: it fits the full sync because that takes minutes; here it
   adds queueing and polling for no gain.

## Design

### Backend

- **Endpoints** (router `app/api/v1/releases.py`), body `ManualSyncIn` (`{user}`), as the sync:
  - `POST /api/v1/releases/applications/{id}/refresh` → `200`, `list[ApplicationRowOut]` with
    one row;
  - `POST /api/v1/releases/products/{id}/refresh` → `200`, `list[ApplicationRowOut]` with the
    product's visible applications (hidden applications, or all of them when the product is
    hidden, are neither read nor returned).
  - `404` for an unknown application or product.
  - `409` with a clear message when a full sync is in progress.
  - Rows have the same shape as in `/status` (flags, tests, stack), so the frontend can put
    them in place.
- **Reading and writing** reuse the sync code: `read_repo`, `read_env` and `apply_reading`
  (`status_page_sources.py`, `status_page_sync.py`), restricted to the requested applications
  and under the same concurrency limit. Same deploy events, same history, same rules:
  a `MANUAL` application reads only REPO.
- **The four outcomes of a request:**
  1. a full sync is in progress → `409`, nothing is read;
  2. the application was read less than **30 s** ago (by the full sync or by another refresh,
     judged on its REPO `checked_at`) → no new read, its stored state is returned. Per
     application: in a product refresh only the applications older than 30 s are read;
  3. otherwise → the application is read and its updated state is returned;
  4. a read fails (e.g. UAT unreachable) → not a request error: the row comes back with that
     cell in its error state, the other cells updated, as in the grid.
- **No overlap with the full sync.** The full sync reads for minutes and writes at the end; a
  refresh writing in between would be overwritten by older readings and create fake rollback
  events. So:
  - the full sync keeps advisory lock 671 in **exclusive** mode, as today;
  - a refresh takes lock 671 in **shared** mode with a non-blocking try, for its transaction
    only (`pg_try_advisory_xact_lock_shared`, on the session's own connection): many refreshes
    run together, and a refresh during a full sync gets `409`;
  - the full sync, before starting, takes lock 673 ("sync pending") and **waits up to 120 s**
    for running refreshes to release the shared lock instead of skipping its run; only if it
    is still not free does it behave as today. Refreshes probe 673 first and get `409` while
    it is held, so a stream of new refreshes cannot starve the sync. (Final-review fix: the
    first version waited 10 s with no pending flag.)
- **Same application refreshed twice at once:** the refresh locks the application's row
  (`SELECT … FOR UPDATE` on `sp_applications`) for the read-and-write; the second request
  waits, then finds a read younger than 30 s and returns the stored state (outcome 2).
- **After a refresh** that changed at least one version, the enrichment task is enqueued, as
  after a sync, so the change summary of the new deploy arrives quickly.
- **What does not change:** `sp_sync_status` and "Ultimo aggiornamento" keep describing the
  full sync. The refresh is logged (`status_page_refresh`, with `requested_by`, application
  ids, outcome); no audit-log entry (it changes no catalog data).
- **Permission:** new `refresh:status_page` in `app/core/permissions.py`, label "Status Page:
  aggiorna applicazione o prodotto", category "Release Status", default `true` for every role,
  guest included. No migration: roles without an explicit value use the default.
- OpenAPI regenerated (`--apim-compatible`); `README.md` ("Release Status") gets one bullet.

### Frontend

- A ↻ icon button:
  - at the end of each application row, in the LINK column;
  - in each product header, next to the counters.
- Both are wrapped in `<Gate action="refresh:status_page">`, with the tooltip / accessible name
  "Aggiorna versioni" (row) and "Aggiorna versioni del prodotto" (product).
- While running: spinner, button disabled. On success the returned rows replace the cached
  ones and the summary (KPI) is refetched.
- `409` → short message "Sincronizzazione in corso, riprova tra poco"; network or server error
  → "Aggiornamento non riuscito".
- Disabled while the full sync is running (from `/sync-status`), with the same message as
  tooltip.
- A click on the button does not open the application detail sheet.
- Copy in Italian; colors from the hub tokens; works in light and dark mode.

## Left to the builder

- The exact wait of the full sync for the shared lock (a few seconds, e.g. via `lock_timeout`
  or a short retry loop), as long as a routine refresh never makes it skip a run.
- How the read/apply code is factored out of `_run_locked` so the sync and the refresh share
  it without changing the sync's behaviour.
- Product refresh concurrency: reuse `STATUS_PAGE_SYNC_CONCURRENCY`.

## Deployment

Backend first (new endpoints and permission), then frontend. No migration. APIM re-import
(two new operations).
