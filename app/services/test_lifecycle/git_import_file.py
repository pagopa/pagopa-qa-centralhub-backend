"""Importa da Git: un feature file (qualsiasi branch) nella bozza di una feature.

Il file è solo il punto di partenza: l'hub apre un branch di lavoro dal branch base con il file
nello stesso percorso e, all'approvazione, la PR dell'hub lo porta su `main`. Il branch di
partenza non viene mai toccato (nessuna PR di pulizia).
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import unquote, urlparse

from app.config import settings
from app.services.test_lifecycle.branch_sync_rules import default_branch_name

logger = logging.getLogger(__name__)

_BLOB = re.compile(r"^/([^/]+/[^/]+)/blob/(.+)$")


class ImportUrlInvalid(Exception):  # noqa: N818
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def parse_blob_url(url: str) -> tuple[str, str]:
    """`(repo, resto)` da `https://github.com/<repo>/blob/<branch>/<percorso>`."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or parsed.netloc.lower() not in (
        "github.com",
        "www.github.com",
    ):
        raise ImportUrlInvalid("Serve un link GitHub del tipo https://github.com/…/blob/…")
    m = _BLOB.match(unquote(parsed.path))
    if not m:
        raise ImportUrlInvalid("Il link deve puntare a un file (…/blob/<branch>/<percorso>)")
    repo, rest = m.group(1), m.group(2).strip("/")
    # branch e percorso finiscono negli URL delle API GitHub: niente segmenti vuoti, `.`, `..`
    if any(seg in ("", ".", "..") for seg in rest.split("/")) or any(
        ch in rest for ch in "\\?#"
    ) or any(ord(ch) < 32 for ch in rest):
        raise ImportUrlInvalid("Il link contiene un percorso non valido")
    # TL_REPO vuoto (modalità Git locale): si accetta il repository del link
    if settings.tl_repo and repo.lower() != settings.tl_repo.lower():
        raise ImportUrlInvalid(f"Il file deve stare nel repository {settings.tl_repo}")
    if not rest.endswith(".feature"):
        raise ImportUrlInvalid("Il link deve puntare a un file .feature")
    return repo, rest


async def resolve_blob(client: Any, url: str) -> tuple[str, str]:
    """`(branch, percorso)`: i branch possono contenere `/`, si prova dal più lungo."""
    _repo, rest = parse_blob_url(url)
    parts = rest.split("/")
    for i in range(len(parts) - 1, 0, -1):
        branch, path = "/".join(parts[:i]), "/".join(parts[i:])
        if await client.branch_exists(branch):
            return branch, path
    raise ImportUrlInvalid("Branch del link non trovato nel repository")


# ── importazione nella bozza ──────────────────────────────────────────────────


class ImportFileNotFound(Exception):  # noqa: N818
    pass


class ImportParseError(Exception):  # noqa: N818
    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


async def import_from_git(
    db: Any,
    feature_id: Any,
    revision_id: Any,
    url: str,
    lock_version: int,
    actor_email: str,
    client: Any,
) -> Any:
    """Sostituisce gli scenari della bozza con quelli del file indicato. Un commit.

    Rete prima dei lock (nessuna transazione aperta durante la lettura del file); poi lock di
    feature e revisione, controlli di stato e `lock_version`, scrittura.
    """
    from datetime import UTC, datetime

    from app.models.test_lifecycle import TlScope
    from app.schemas.test_lifecycle import TlImportGitResult
    from app.services.test_lifecycle import features as features_svc
    from app.services.test_lifecycle import history
    from app.services.test_lifecycle.actors import resolve_actor
    from app.services.test_lifecycle.file_import import (
        fill_revision,
        parse_import_text,
        read_git_source,
    )

    await resolve_actor(db, actor_email)  # 403 prima della rete
    await db.rollback()

    branch, path, file = await read_git_source(client, url)
    data = await parse_import_text(db, file.text)
    ignored = data.ignored_tags

    actor = await resolve_actor(db, actor_email)
    feature = await features_svc._lock_feature(db, feature_id)
    rev = await features_svc._lock_revision(db, feature_id, revision_id)
    if feature.working_revision_id != rev.id:
        raise features_svc.RevisionLockedError(rev.status)
    features_svc._require_draft(rev)
    features_svc._require_lock(rev, lock_version)
    scope = await db.get(TlScope, feature.scope_id)
    replaced, imported = await fill_revision(db, feature, rev, scope, data)
    feature.import_source = {
        "url": url.strip(),
        "branch": branch,
        "path": path,
        "blob_sha": file.blob_sha,
        "imported_at": datetime.now(UTC).isoformat(),
    }
    # the working branch of the draft: opened below, after the commit, with the imported file
    if rev.work_branch is None:
        rev.work_branch = default_branch_name(feature.code, rev.number)
    history.record_event(
        db,
        feature.id,
        "tl.feature.imported",
        actor,
        {
            "url": url.strip(),
            "branch": branch,
            "path": path,
            "scenarios": imported,
            "replaced": replaced,
        },
    )
    await db.commit()
    await _open_working_branch(db, feature_id, revision_id, actor_email, client)
    db.expunge_all()  # oggetti scaduti dal commit: il dettaglio li rilegge da zero
    detail = await features_svc.get_feature_detail(db, feature_id, actor_email)
    return TlImportGitResult(feature=detail, ignored_tags=ignored, replaced=replaced)


# ── branch di lavoro ──────────────────────────────────────────────────────────


async def _open_working_branch(
    db: Any, feature_id: Any, revision_id: Any, actor_email: str, client: Any
) -> None:
    """Opens the working branch from the base branch and writes the imported file on it.

    Best effort: the import is already committed, a Git problem is only logged and the branch is
    created at the first push. The file is written over what is on the branch only when the
    branch was created just now: a branch that already exists (a name chosen at Riapri, an
    earlier import) may hold someone's work, and then the sync state asks the person.
    """
    from sqlalchemy import select

    from app.models.test_lifecycle import TlFeatureRevision
    from app.services.test_lifecycle import branch_sync, leftover_branch
    from app.services.test_lifecycle.actors import resolve_actor
    from app.services.test_lifecycle.git_client import TlGitError, TlGitNotConfigured

    try:
        branch = (
            await db.execute(
                select(TlFeatureRevision.work_branch).where(TlFeatureRevision.id == revision_id)
            )
        ).scalar_one()
        await db.rollback()  # no transaction open during the network (and no expired objects)
        actor = await resolve_actor(db, actor_email)
        branch = await leftover_branch.free_branch(db, client, feature_id, revision_id, branch)
        created = await branch_sync.ensure_branch(client, branch, settings.tl_base_branch)
        await branch_sync.push(db, feature_id, revision_id, actor, client, overwrite=created)
    except (
        TlGitError,
        TlGitNotConfigured,
        branch_sync.SyncNotAllowedError,
        branch_sync.RepoChangedError,
    ):
        logger.warning("working branch not opened for the import of %s", feature_id, exc_info=True)
        await db.rollback()
