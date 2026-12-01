# Test Lifecycle — Create a feature from a feature file — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let users create a Test Lifecycle feature in one step from a local `.feature` file or a GitHub link, with a preview, and choose the file's repository path until publication.

**Architecture:** Backend (FastAPI + SQLAlchemy async, `pagopa-qa-centralhub-backend`): the parse/fill logic of `import_from_git` is extracted into a shared module; new `import-preview` and `import` endpoints reuse it inside `create_feature`'s transaction; a new `TlFeature.target_path` column joins `revision_file_path` and is editable via `PATCH /features/{id}`; `branch_sync.push` deletes the old file when the path moved. Frontend (Next.js + React Query, `pagopa-qa-centralhub-frontend`): `CreateFeatureDialog` gains a source selector and a preview box; `FeatureMetaPanel` gains the path field.

**Tech Stack:** Python 3 / FastAPI / SQLAlchemy / Alembic / pytest (local Postgres, `tests/_db.py`, `tests/tl_fakes.py`); TypeScript / Next.js 16 / React 19 / TanStack Query / Vitest + Testing Library.

**Spec:** `docs/superpowers/specs/2026-12-01-test-lifecycle-create-from-file-design.md` (backend repo)

## Global Constraints

- Upload: max **1 MB** (1_048_576 bytes of UTF-8 content), filename must end in `.feature`.
- Path rules: relative, ends in `.feature`, no empty / `.` / `..` segments, no `\`, `?`, `#`, no control chars (ord < 32); max 500 chars.
- Path precedence in `revision_file_path`: `git_path` > `target_path` > `import_source.path` > generated.
- `target_path` editable only while `git_path` is null.
- Upload source: `import_source = {"origin": "upload", "filename": ..., "imported_at": ...}`, no `path`, no working branch opened.
- Git source: same `import_source` and working branch behavior as today's `import_from_git`.
- The title in the create body wins over the file title.
- Header `# qa-hub: <CODE>` naming an existing feature → preview reports `existing_feature`, create refuses (409 `import_already_in_hub`).
- API changes are additive. After backend schema changes regenerate OpenAPI: `uv run --extra dev python -m scripts.generate_openapi --apim-compatible`.
- Code comments, error codes, docs and commit messages in English; UI copy in Italian (as the rest of the UI).
- Git: work on new branches from `main` in both repos (`feature/tl-create-from-file`); **never commit or push**: each task ends with a checkpoint where the diff is shown to the user, who commits.

## Review Focus

1. **Path changed after the working branch exists** — the next push must write the new path and remove the old file in the branch; status must not report a phantom "repo changed". Test in Task 4.
2. **Two features choosing the same path** (`target_path` vs another feature's `git_path`, `target_path` or `import_source.path`) — rejected with 409 `path_in_use`. Test in Task 2.
3. **Failed import leaves nothing behind** — parse error / missing Git file at create: no `TlFeature` row, scope `next_feature_number` unchanged. Test in Task 3.
4. **Non-UTF-8 or oversized upload** — 422 with a clear message, not a 500. Test in Task 3.
5. **User changes scope/file/link after the preview** — the stale preview is discarded and "Crea feature" is disabled until a new preview. Test in Task 5.

---

### Task 0: Branches

- [ ] **Step 1:** In both repos: `git status` must be clean (else stop and ask the user). `git checkout main && git pull --ff-only && git checkout -b feature/tl-create-from-file`.

### Task 1: Extract the shared file-import logic (backend, refactor)

**Files:**
- Create: `app/services/test_lifecycle/file_import.py`
- Modify: `app/services/test_lifecycle/git_import_file.py` (`import_from_git`)
- Test: `tests/test_tl_file_import.py`; existing `tests/test_tl_import_git.py` must stay green

**Interfaces:**
- Produces:
  - `@dataclass ParsedImport: text: str; parsed: ParsedFeature; feature_tags: list[str]; ignored_tags: list[str]; test_type: str | None; header_code: str | None`
  - `async def parse_import_text(db, text: str) -> ParsedImport` — normalizes, parses with `known_tags`, computes `ignored_tags`/`test_type` exactly as `import_from_git` does today; raises `ImportParseError` (re-exported from `git_import_file`) on parse errors or zero scenarios. Calls `db.rollback()` after reading the catalog (no transaction held for callers that go to the network next).
  - `async def fill_revision(db, feature: TlFeature, rev: TlFeatureRevision, scope: TlScope, data: ParsedImport) -> int` — deletes current contents + orphan identities, creates scenarios/contents/aliases, sets description/background, `next_scenario_number`, `test_type` (if file has one), bumps `lock_version`; returns number of replaced scenarios. No commit, no history event.
  - `async def read_git_source(client, url: str) -> tuple[str, str, GitFile]` — `(branch, path, file)`; raises `ImportUrlInvalid` / `ImportFileNotFound`.

- [ ] **Step 1: Write failing tests** in `tests/test_tl_file_import.py`:
  - `test_parse_import_text_reports_title_scenarios_and_test_type` — with `FILE` from `test_tl_import_git.py` plus a `@api` feature tag: `data.parsed.title == "Recupero FdR pubblicati per organizzazione"`, `len(data.parsed.scenarios) == 2`, `data.test_type == "api"`, `data.header_code is None`.
  - `test_parse_import_text_reads_the_hub_header` — text starting `# qa-hub: FdR3_007\n` → `data.header_code == "FdR3_007"`.
  - `test_parse_import_text_rejects_a_file_without_scenarios` — raises `ImportParseError` with `"Il file non contiene scenari"` in `reasons`.
- [ ] **Step 2:** Run `uv run pytest tests/test_tl_file_import.py -v` → FAIL (module missing).
- [ ] **Step 3:** Implement `file_import.py` by moving code out of `import_from_git` (header code via `parsed.code`); rewrite `import_from_git` as: `read_git_source` → `parse_import_text` → locks/checks → `fill_revision` → `import_source`, work branch, history, commit (unchanged behavior).
- [ ] **Step 4:** Run `uv run pytest tests/test_tl_file_import.py tests/test_tl_import_git.py tests/test_tl_import_git_link.py -v` → all PASS.
- [ ] **Step 5: Checkpoint** — `uv run ruff check . && uv run mypy .`; show diff to the user.

### Task 2: `target_path` column, precedence and edit (backend)

**Files:**
- Create: `alembic/versions/0050_tl_feature_target_path.py` (revises `0049`), `app/services/test_lifecycle/repo_path.py`
- Modify: `app/models/test_lifecycle.py` (`TlFeature.target_path: Mapped[str | None] = mapped_column(String(500))`), `app/services/test_lifecycle/git_publish.py` (`revision_file_path`), `app/schemas/test_lifecycle.py` (`TlFeatureDetail.target_path`, `TlFeatureUpdate.target_path`), `app/services/test_lifecycle/features.py` (`update_feature`, detail builder)
- Test: `tests/test_tl_target_path.py`

**Interfaces:**
- Produces:
  - `def validate_repo_path(value: str) -> str` — strips, enforces Global Constraints path rules, raises `ValueError("<italian message>")`.
  - `async def path_in_use(db, path: str, exclude_feature_id: uuid.UUID | None) -> str | None` — returns the code of another feature whose `git_path`, `target_path` or `import_source->>'path'` equals `path`.
  - `class PathLockedError(Exception)`, `class PathInUseError(Exception): code: str` → `_translate`: 409 `path_locked`, 409 `path_in_use` ("Percorso già usato dalla feature <CODE>").
  - `TlFeatureDetail.target_path: str | None`, `TlFeatureDetail.file_path: str` (the effective `revision_file_path` of the working or published revision, for the UI placeholder).
  - `GET /features/{id}/path-check?path=...` → `{ "exists_on_base": bool }` (warning only; uses `client.get_file(path, settings.tl_base_branch)`; `False` when Git not configured).

- [ ] **Step 1: Write failing tests:**
  - `test_revision_file_path_precedence` — unit: git_path wins; then target_path; then import_source.path; then generated.
  - `test_patch_sets_and_clears_target_path` — PATCH `{"target_path": "src/x/a.feature"}` → detail `target_path` and `file_path` equal it; PATCH `null` → generated path back.
  - `test_patch_rejects_bad_paths` — each of `"../a.feature"`, `"a.txt"`, `"/abs/a.feature"`, `"a//b.feature"`, `"a?.feature"` → 422.
  - `test_patch_rejects_a_path_used_by_another_feature` — second feature same path → 409 `path_in_use`; also against another feature's `import_source.path`.
  - `test_patch_refused_once_published` — feature with `git_path` set → 409 `path_locked`.
  - `test_path_check_reports_existing_file` — fake git seeded file → `exists_on_base is True`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement migration (`op.add_column("tl_features", sa.Column("target_path", sa.String(500)), schema="qachub")`), model, precedence, validation in schema validators, checks in `update_feature` (not in `_DRAFT_ONLY_FIELDS`: the rule is `git_path is None`), route.
- [ ] **Step 4:** Run `uv run alembic upgrade head && uv run pytest tests/test_tl_target_path.py tests/test_tl_git_publish.py tests/test_tl_branch_sync.py -v` → PASS.
- [ ] **Step 5: Checkpoint** — ruff, mypy, OpenAPI; show diff.

### Task 3: Preview and create-from-file endpoints (backend)

**Files:**
- Modify: `app/schemas/test_lifecycle.py`, `app/services/test_lifecycle/features.py` (`create_feature`), `app/api/v1/test_lifecycle.py` (routes + `_translate`)
- Create: `app/services/test_lifecycle/feature_import.py`
- Test: `tests/test_tl_feature_import.py`

**Interfaces:**
- Consumes: Task 1 `parse_import_text`, `fill_revision`, `read_git_source`; Task 2 `validate_repo_path`, `path_in_use`, `PathInUseError`, `TlFeature.target_path`.
- Produces (schemas):
  - `TlImportFileSource(BaseModel): source: Literal["upload", "git"]; filename: str | None = Field(None, max_length=255); content: str | None = Field(None, max_length=1_048_576); url: str | None = Field(None, max_length=2000)` — validator: `upload` needs `filename` ending `.feature` and `content`; `git` needs `url`.
  - `TlImportPreviewRequest(TlImportFileSource): scope_id: uuid.UUID; actor_email: str`
  - `TlImportPreview(BaseModel): title: str; test_type: TestType | None; scenarios: list[str]; ignored_tags: list[str]; has_header: bool; source_path: str | None; existing_feature: TlExistingFeatureRef | None` with `TlExistingFeatureRef: id: uuid.UUID; code: str`
  - `TlFeatureImportCreate(TlFeatureCreate, TlImportFileSource): target_path: str | None = None` (validated with Task 2's `validate_repo_path`; checked with `path_in_use` before inserting).
  - Result: reuse `TlImportGitResult` (`replaced` = 0).
- Produces (service, `feature_import.py`):
  - `async def preview_import(db, req: TlImportPreviewRequest, client) -> TlImportPreview`
  - `async def create_from_file(db, data: TlFeatureImportCreate, client) -> TlImportGitResult`
  - `class ImportAlreadyInHub(Exception): code: str; feature_id: uuid.UUID`
- Produces (features.py): `create_feature(db, data, *, commit: bool = True) -> uuid.UUID` and a helper returning `(feature, revision, scope)` so `create_from_file` can fill before commit. Choose: split into `_insert_feature(db, data) -> tuple[TlFeature, TlFeatureRevision, TlScope]` (no commit) used by both.
- Routes: `POST /features/import-preview` → `TlImportPreview` (200); `POST /features/import` → `TlImportGitResult` (201). Register both **before** `/features/{feature_id}` routes.
- `_translate`: `ImportAlreadyInHub` → 409 `{"code": "import_already_in_hub", "message": "Questo file è già la feature <CODE>", "feature_id": ...}`; `ValueError` from upload decode → covered by Pydantic (content is `str`, so non-UTF-8 is a 422 at request parsing).

- [ ] **Step 1: Write failing tests** in `tests/test_tl_feature_import.py` (reuse fixtures `client, scope, actor`, `git` fixture pattern from `test_tl_import_git.py`):
  - `test_preview_upload_writes_nothing` — 200, `title`, `len(scenarios) == 2`, `has_header is False`, `source_path is None`; `count(TlFeature) == 0` after.
  - `test_preview_git_returns_source_path` — `source_path == PATH`.
  - `test_preview_flags_a_file_already_in_the_hub` — create feature, text with `# qa-hub: <its code>` → `existing_feature["code"] == code`.
  - `test_create_from_upload` — 201; `feature.working_revision.title == body title` (not file title); 2 scenarios with hub tags `@<scope>_001_01/02`; `import_source["origin"] == "upload"`, no `"path"` key; `working_revision.work_branch is None`; history has `tl.feature.created` and `tl.feature.imported`.
  - `test_create_from_git_opens_the_working_branch` — `import_source["path"] == PATH`; `work_branch == default_branch_name(code, 1)`; fake git has the branch.
  - `test_create_with_parse_error_leaves_nothing` — body content without scenarios → 422 `import_parse_error`; `count(TlFeature) == 0`; scope `next_feature_number` unchanged.
  - `test_create_from_missing_git_file_leaves_nothing` — 404 `import_file_not_found`; no feature.
  - `test_create_refuses_a_file_already_in_the_hub` — 409 `import_already_in_hub`.
  - `test_create_accepts_target_path` — create with `target_path` → detail `target_path` set; with a path used by another feature → 409 `path_in_use` and no feature created.
  - `test_upload_rules` — filename `x.txt` → 422; content of 1_048_577 chars → 422; `source="upload"` without content → 422.
- [ ] **Step 2:** Run `uv run pytest tests/test_tl_feature_import.py -v` → FAIL (404 routes).
- [ ] **Step 3:** Implement schemas, `_insert_feature`, `feature_import.py`, routes, `_translate`. Order in `create_from_file`: resolve actor → (git) `read_git_source` → `parse_import_text` → header check (`TlFeature.code == header_code`) → `_insert_feature` → `fill_revision` → set `import_source`, `target_path`, history `tl.feature.imported` `{source, filename|url, path, scenarios}` → commit → (git) `_open_working_branch` → detail. `test_type`: body value if given, else file's, else scope default.
- [ ] **Step 4:** Run `uv run pytest tests/test_tl_feature_import.py tests/test_tl_features.py -v` → PASS.
- [ ] **Step 5: Checkpoint** — ruff, mypy, regenerate OpenAPI; show diff.

### Task 4: Move the file on the working branch when the path changes (backend)

**Files:**
- Create: `alembic/versions/0051_tl_revision_work_path.py`
- Modify: `app/models/test_lifecycle.py` (`TlFeatureRevision.work_path: Mapped[str | None] = mapped_column(String(500))`), `app/services/test_lifecycle/branch_sync.py` (`_Snapshot.saved_path`, `push`, `get_status`), `git_import_file._open_working_branch` and `push_for_submit` if they write the file (set `work_path`)
- Test: `tests/test_tl_branch_move.py`

**Interfaces:**
- Consumes: Task 2 `target_path` and `revision_file_path`.
- Produces: every successful write of the feature file on a working branch sets `rev.work_path = snap.path`.

- [ ] **Step 1: Write failing tests:**
  - `test_push_after_path_change_moves_the_file` — create from Git (branch opened, `work_path == PATH`), PATCH `target_path = "src/integration/fdr3/feature/NEW.feature"`, push → fake branch has `NEW.feature`, has no `PATH`; `work_path` updated; history `tl.git.pushed` payload has `"moved_from": PATH`.
  - `test_status_after_path_change_is_hub_unsynced_not_repo_changed` — `get_status` → `hub_unsynced is True`, `repo_changed is False`.
  - `test_push_when_old_file_already_gone` — delete old file in fake first → push succeeds, only new file written.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement: in `push`, when `snap.saved_path` and `snap.saved_path != snap.path`, fetch the old file; if present `client.delete_file(old, branch, snap.message, old.blob_sha)` before `put_file`; treat the new path as having no saved repo sha (so `repo_changed` is evaluated only if a file already exists at the new path). In `get_status`, when paths differ report `hub_unsynced=True`, `repo_changed=False` unless a file at the new path differs. Add `delete_file` to `NoGitClient` refusals.
- [ ] **Step 4:** Run `uv run pytest tests/test_tl_branch_move.py tests/test_tl_branch_*.py -v` → PASS.
- [ ] **Step 5: Checkpoint** — ruff, mypy; show diff.

### Task 5: "Nuova feature" dialog with source selector and preview (frontend)

**Files:**
- Modify: `src/types/test-lifecycle.ts`, `src/hooks/useTestLifecycle.ts`, `src/components/test-lifecycle/CreateFeatureDialog.tsx`
- Create: `src/components/test-lifecycle/ImportPreviewBox.tsx`
- Test: `src/components/test-lifecycle/CreateFeatureDialog.test.tsx`

**Interfaces:**
- Consumes: Task 3 endpoints and schemas.
- Produces (types): `TlImportFileSource = { source: "upload"; filename: string; content: string } | { source: "git"; url: string }`; `TlImportPreview` (mirrors backend); `TlFeatureImportCreate = TlFeatureCreate & TlImportFileSource & { target_path?: string | null }`; `TlImportSource` gains optional `origin?: "upload"`, `filename?: string` and `url/branch/path/blob_sha` become optional.
- Produces (hooks): `useTlImportPreview()` (mutation, POST `${BASE}/features/import-preview`), `useCreateTlFeatureFromFile()` (mutation, POST `${BASE}/features/import`, same invalidations as `useCreateTlFeature`).
- Produces: `ImportPreviewBox({ preview }: { preview: TlImportPreview })`.

Behavior (copy is fixed):
- Segmented control labels: `Vuota` / `Da file` / `Da Git` (role `radiogroup`, aria-label `Origine`).
- Da file: `<input type="file" accept=".feature">` labelled `Feature file`; read with `file.text()`; reject client-side > 1 MB with `Il file supera 1 MB.` and non-`.feature` with `Serve un file .feature.`; on read → preview.
- Da Git: input labelled `Link al feature file su GitHub` + button `Leggi`.
- Preview success: set title (unless user already typed one after the preview) and test type from preview; box shows `N scenari` + list, `Tag non importati: @a, @b` when any, and when `!has_header`: `Il file non ha l'intestazione dell'hub: i tag verranno assegnati all'importazione.`; when `existing_feature`: `Questo file è già la feature <CODE>` with link `/test-lifecycle/<id>` and submit disabled.
- Field `Percorso sul repository` (optional): Da file → empty, placeholder `<repo_folder>/<CODICE>_<slug>.feature`; Da Git → prefilled with `source_path`.
- Changing scope, file, link or source clears the preview; submit (`Crea feature`) in file/git modes requires a current preview without `existing_feature`.
- Errors: `apiErrorMessage` + `apiErrorReasons` as today.

- [ ] **Step 1: Write failing tests** (extend the existing mock of `@/hooks/useTestLifecycle` with the two new hooks):
  - `it("keeps today's empty creation as default")` — `Vuota` checked; submit calls `useCreateTlFeature().mutate`.
  - `it("previews an uploaded file and prefills title and test type")` — `userEvent.upload` a `File(["…"], "a.feature")`; preview mock resolves `{title: "Recupero", test_type: "api", scenarios: ["S1","S2"], ignored_tags: ["foo"], has_header: false, source_path: null, existing_feature: null}` → Titolo `"Recupero"`, Test type `"api"`, text `2 scenari`, `Tag non importati: @foo`, header warning visible.
  - `it("creates from file with the edited title and the path")` — import mutation called with `{source:"upload", filename:"a.feature", content, title:"Nuovo", target_path:"src/x/a.feature", scope_id:"s1", ...}`.
  - `it("rejects a non .feature file and a file over 1 MB")` — messages shown, preview not called.
  - `it("blocks a file that is already in the hub")` — link to `/test-lifecycle/f9`, `Crea feature` disabled.
  - `it("discards the preview when the scope or the file changes")` — after preview, change scope → box gone, `Crea feature` disabled.
  - `it("prefills the path from a Git link")` — `Da Git`, type URL, `Leggi` → path field value `source_path`.
- [ ] **Step 2:** `npx vitest run src/components/test-lifecycle/CreateFeatureDialog.test.tsx` → FAIL.
- [ ] **Step 3:** Implement types, hooks, dialog, box.
- [ ] **Step 4:** Run the test file → PASS; `npm run lint && npx tsc --noEmit && npm test` → PASS.
- [ ] **Step 5: Checkpoint** — show diff.

### Task 6: Path field on the feature page, origin display, guide (frontend)

**Files:**
- Modify: `src/components/test-lifecycle/FeatureMetaPanel.tsx`, `src/types/test-lifecycle.ts` (`TlFeatureDetail.target_path`, `file_path`; `TlFeatureUpdate.target_path`), `src/hooks/useTestLifecycle.ts` (`useTlPathCheck(featureId, path)` query, enabled when path non-empty, debounced 400 ms by caller), any component that renders `import_source.branch/path` (grep `import_source`) to handle `origin: "upload"`, `src/app/(portal)/test-lifecycle/guida/page.tsx`
- Test: `FeatureMetaPanel.test.tsx`, test of the component showing provenance

- [ ] **Step 1: Write failing tests:**
  - `it("edits the repository path while not published")` — field `Percorso sul repository` shows `target_path`, placeholder `file_path`; blur with new value → `saveFeature({ target_path: "src/x/b.feature" })`; empty → `{ target_path: null }`.
  - `it("shows the path read-only once published")` — `git_path` set → text, no input.
  - `it("warns when the file already exists on main")` — path-check mock `{exists_on_base: true}` → `Esiste già un file con questo percorso su main.`
  - `it("shows an uploaded origin")` — `import_source: {origin:"upload", filename:"a.feature", imported_at}` → `Importata da file locale: a.feature`, no branch link.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement; add a "Creare una feature da un file" section to the guide page (Da file / Da Git, preview, path editable until publication).
- [ ] **Step 4:** `npm run lint && npx tsc --noEmit && npm test` → PASS.
- [ ] **Step 5: Checkpoint** — show diff.

### Task 7: Docs and end-to-end check

- [ ] **Step 1:** Backend `README.md` Test Lifecycle section: add the two endpoints and `target_path` precedence. Spec status → "approved".
- [ ] **Step 2:** Run the app locally (backend with local Git mode + frontend), create one feature from an uploaded file and one from a Git link, change the path on the second and push: check the branch has only the new file.
- [ ] **Step 3:** Full suites: backend `uv run pytest && uv run ruff check . && uv run mypy .`; frontend `npm run lint && npx tsc --noEmit && npm test`. Report results.
- [ ] **Step 4:** Prepare for the user (no commit/PR by the agent): per repo, branch name, changed files, diff summary, proposed Conventional Commit messages and PR title/description; note deploy order: **backend first** (frontend calls new endpoints; backend changes are additive).
