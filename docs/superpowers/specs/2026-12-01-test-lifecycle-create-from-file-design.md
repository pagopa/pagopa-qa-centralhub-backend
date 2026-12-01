# Test Lifecycle — Create a feature from a feature file — Design

Date: 2026-12-01 · Status: approved · Extends: `2026-11-21-test-lifecycle-import-from-git-design.md`

## Why

Adding an existing feature file to the hub takes two steps today. First the user creates an empty
feature in the "Nuova feature" dialog: scope, title, owner, test type. Then they open it and use
"Importa da Git" with a GitHub link to fill in the scenarios. The goal is a single step: create the
feature directly from the file.

The file can also live on the user's own computer, not only on a Git branch. Analysts often don't
work with Git but have a `.feature` file they want to reuse. The destination path in
`pagopa-platform-integration-test` does not have to be decided by the person creating the feature.
It can be set later, also by a more technical user, as long as it is set before publication.

## Goals

- Create a feature (feature + revision 1 in draft + scenarios) from a file in one step, starting
  from the "Nuova feature" dialog.
- Two sources: **local file** (upload from the browser) and **Git link** (the same link accepted by
  "Importa da Git" today).
- Before creating, show a **preview** of what will be imported: title, scenarios, ignored tags,
  parse errors.
- Let users choose the **file path in the repository**, editable until the feature is published.

## Non-goals

- Changing how the editor handles headers, mandatory or custom tags after import. Once the feature
  exists, the user fixes tags in the scenario editor as today (catalog suggestions + custom tags).
- Importing several files at once.
- Moving the file of a feature that is already published (`git_path` set).
- Removing "Importa da Git" inside an existing draft: it stays as it is.

## Anti-goals

- A failed import must never leave a half-created feature behind (an empty feature, a burned code).
- The local-file path must not need Git or GitHub to work.

## Approaches considered

- **A — One-shot create + import, with a preview (chosen).** The dialog gets a source selector. A
  preview call parses the file without writing anything. A single create call then writes feature,
  revision and scenarios in one transaction, reusing the "Importa da Git" parsing. It is atomic and
  shows the user what will happen before anything is created.
- **B — Frontend-only, two calls.** The dialog creates the empty feature, then calls the existing
  import (extended to accept uploaded content). Less backend work, but it is not atomic (a failed
  import leaves an empty feature) and there is no preview.
- **C — Same as A, but behind a separate "Importa feature" button.** Same backend. The difference is
  the entry point only; rejected so there is a single place where features start.

## Behavior

### "Nuova feature" dialog (frontend)

- At the top, a segmented control: **Vuota** (today's behavior, default) / **Da file** / **Da Git**.
- **Da file:** a file picker (`accept=".feature"`). The browser reads the text and sends it to the
  preview.
- **Da Git:** a link field + "Leggi" button that sends the link to the preview.
- After a successful preview:
  - **Titolo** is prefilled from the `Feature:` line and stays editable.
  - **Test type** is prefilled from the file tags if present, otherwise from the scope (as today),
    and stays editable.
  - A summary box shows: number of scenarios with their titles (collapsible), ignored tags, and a
    warning when the file has no `# qa-hub:` header ("i tag dell'hub verranno assegnati
    all'importazione").
  - **Percorso sul repository** (optional): for Da file it is empty, with the generated default as
    placeholder (`<scope repo_folder>/<CODE>_<slug>.feature`). The code is not known yet, so show
    `<CODICE>`. For Da Git it is prefilled with the source path.
- Parse errors are shown in the dialog and "Crea feature" stays disabled.
- Changing scope, file or link discards the previous preview.
- On success, navigate to the new feature as today.

### Preview (backend)

`POST /test-lifecycle/features/import-preview`

- Body: `{ source: "upload", filename, content }` or `{ source: "git", url }`, plus `scope_id` and
  `actor_email`.
- It writes nothing. It returns: `title`, `test_type`, `scenarios` (titles), `ignored_tags`,
  `errors`, `has_header`, `source_path` (Git only), `existing_feature` (see below).
- Git source: same link validation and errors as "Importa da Git" (`parse_blob_url`,
  `resolve_blob`).

### Create (backend)

`POST /test-lifecycle/features/import`

- Body: the `TlFeatureCreate` fields (`scope_id`, `title`, `design_owner_id`, `test_type`,
  `actor_email`), plus the source (as in the preview) and an optional `target_path`.
- Network reads happen first, then one transaction. Like `create_feature`, it creates feature and
  revision 1. Then it fills the revision with the file content using the same rules as
  `import_from_git`:
  - description, background, scenarios;
  - new hub identity tags; old identity tags become aliases;
  - keepable tags are kept, and the ignored ones are listed.
  It records `tl.feature.created` and `tl.feature.imported`, then commits.
- **Git source:** `import_source` is the same as today (url, branch, path, blob, date). The working
  branch is opened after the commit, as today.
- **Upload source:** `import_source = { origin: "upload", filename, imported_at }` and no `path`
  (the original location on the user's computer means nothing to the repo). No working branch is
  opened at import: the draft behaves like a feature created empty.
- The title in the body wins over the file title (the user may have edited it).
- Response: `TlImportGitResult`-like (`feature`, `ignored_tags`). `replaced` is always 0.

### Repository path

- New nullable column `TlFeature.target_path` (String 500).
- `revision_file_path` precedence becomes: `git_path` > `target_path` > `import_source.path` >
  generated path.
- It can be set at creation (import) and changed afterwards from the feature page (meta panel,
  "Percorso sul repository" field), on **any** feature with `git_path` empty. Once published it is
  read-only. (My call: it is cheap and gives every feature the same rule, not only imported ones.)
- Validation:
  - relative path, ends in `.feature`;
  - no empty, `.` or `..` segments, no `\`, `?`, `#` or control characters (same checks as
    `parse_blob_url`);
  - not used as `git_path` or `target_path` by another feature.
  - If the file already exists on the base branch and does not belong to this feature, the field
    shows a warning, not a block (the import-from-main case already works this way).
- If the path changes while the draft has a working branch, the next push writes the file at the
  new path and deletes the old one on the working branch in the same sync (`delete_file` already
  exists in the Git clients).

### Files that already belong to the hub

When the file has a `# qa-hub: <CODE>` header whose code is an existing feature, the preview
returns `existing_feature` (code + id). The dialog then shows "Questo file è già la feature
<CODE>", with a link, and blocks creation. (My call: it avoids two features for the same file. A
header with an unknown code is treated as a file without a header.)

## Constraints

- Permissions: the same as feature creation today.
- Upload size: 1 MB maximum, UTF-8 text, `.feature` extension. (My call; feature files are a few
  KB.)
- Works in local Git mode (Git source) and without any Git configured (upload source).
- Tests without a real GitHub, as for the existing import.

## Left to the builder

- Extracting from `import_from_git` a shared function that fills a revision from parsed text, used
  by both "Importa da Git" and the new create.
- The Alembic migration for `target_path`, and exposing it in `TlFeatureDetail` and
  `TlFeatureUpdate`.
- The dialog layout and the summary box.
- Updating the Test Lifecycle guide page (`/test-lifecycle/guida`) with the new flow.
