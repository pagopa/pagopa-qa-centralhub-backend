"""Pubblicazione della revisione approvata: feature file su un branch e pull request."""

from __future__ import annotations

import logging
import re
import unicodedata
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.test_lifecycle import (
    TlFeature,
    TlFeatureRevision,
    TlIssueKind,
    TlRevisionStatus,
    TlScope,
)
from app.models.user import User
from app.schemas.test_lifecycle import TlFeatureDetail
from app.services.test_lifecycle import features as features_svc
from app.services.test_lifecycle import history, leftover_branch
from app.services.test_lifecycle import issues as issues_svc
from app.services.test_lifecycle.advisory_lock import try_advisory_lock
from app.services.test_lifecycle.branch_sync_rules import blob_sha
from app.services.test_lifecycle.gherkin import render_feature_file
from app.services.test_lifecycle.git_client import TlGitClient, TlGitError
from app.services.test_lifecycle.log_safe import log_safe

SLUG_MAX = 60
UNEXPECTED_ERROR = "Errore imprevisto nella creazione della PR"
logger = logging.getLogger(__name__)
NOT_CONFIGURED_ERROR = "Git non configurato: nessun token GitHub"


class PublishNotAllowedError(Exception):
    """La revisione non è approvata o ha già una PR aperta/mergiata."""


class RepoFolderMissingError(Exception):
    pass


class PublishInProgressError(Exception):
    """Un'altra richiesta sta già creando la PR di questa revisione."""


def slugify(title: str) -> str:
    ascii_title = (
        unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    )
    slug = re.sub(r"[^A-Za-z0-9]+", "_", ascii_title)[:SLUG_MAX]
    return slug.strip("_") or "feature"


def feature_path(scope: TlScope, feature: TlFeature, title: str) -> str:
    folder = (scope.repo_folder or "").strip().strip("/")
    name = f"{feature.code}_{slugify(title)}.feature"
    return f"{folder}/{name}" if folder else name


def revision_file_path(scope: TlScope, feature: TlFeature, revision: TlFeatureRevision) -> str:
    """Where the feature file lives: published, chosen, imported or generated path, in order."""
    imported = (feature.import_source or {}).get("path")
    return (
        feature.git_path
        or feature.target_path
        or imported
        or feature_path(scope, feature, revision.title)
    )


def branch_name(feature: TlFeature, revision: TlFeatureRevision) -> str:
    """Branch opened on approval, led by the implementation task key when there is one."""
    lead = f"{feature.jira_impl_key}-" if feature.jira_impl_key else ""
    return f"qa-hub/{lead}{feature.code}-r{revision.number}"


def pr_title(feature: TlFeature, revision: TlFeatureRevision) -> str:
    """Titolo della PR, con in testa la chiave del task Jira di implementazione.

    Con la chiave nel titolo Jira collega la PR al task e, con l'automazione di default,
    lo porta in Done al merge. Senza task di implementazione resta quello di progettazione.
    """
    title = f"[{feature.code}] {revision.title} (r{revision.number})"
    key = feature.jira_impl_key or feature.jira_design_key
    return f"{key} {title}" if key else title


def commit_message(scope: TlScope, feature: TlFeature, revision: TlFeatureRevision) -> str:
    return f"test({scope.code}): {feature.code} r{revision.number}"


def pr_body(feature: TlFeature, revision: TlFeatureRevision, scenario_tags: list[str]) -> str:
    lines: list[str] = []
    base_url = settings.tl_hub_base_url.rstrip("/")
    if base_url:
        lines.append(f"Hub: {base_url}/test-lifecycle/{feature.id}")
    lines.append(f"Autore: {revision.created_by}")
    lines.append(f"Approvato da: {revision.approved_by or '-'}")
    lines.append("Scenari:")
    lines.extend(f"- {tag}" for tag in scenario_tags)
    source = feature.import_source or {}
    if source.get("branch"):
        lines.append("")
        lines.append(f"Importata da `{source['branch']}`: `{source['path']}`.")
        if source["branch"] != settings.tl_base_branch:
            lines.append("Il file originale resta sul branch di partenza, che l'hub non tocca.")
    return "\n".join(lines) + "\n"


async def record_not_configured(db: AsyncSession, revision_id: uuid.UUID) -> None:
    """Git non configurato: l'approvazione resta valida, nessuna anomalia (non è un guasto)."""
    rev = await db.get(TlFeatureRevision, revision_id)
    if rev is not None:
        rev.pr_error = NOT_CONFIGURED_ERROR
        await db.commit()
        await db.refresh(rev)


@asynccontextmanager
async def _pr_advisory_lock(db: AsyncSession, revision_id: uuid.UUID) -> AsyncIterator[None]:
    """Lock advisory per revisione (non bloccante): `PublishInProgressError` se occupato."""
    async with try_advisory_lock(db, f"tl_pr:{revision_id}") as got:
        if not got:
            raise PublishInProgressError(str(revision_id))
        yield


async def _record_failure(
    db: AsyncSession,
    feature_id: uuid.UUID,
    revision_id: uuid.UUID,
    message: str,
    branch: str,
    synced: tuple[str, str] | None = None,
) -> None:
    """Records the failure. `synced` = (repository sha, hub sha) of a branch and file that the
    attempt did create: they are kept, or the next attempt would take the hub's own file for a
    developer's and not write the new content over it."""
    feature = await features_svc._lock_feature(db, feature_id)
    rev = await features_svc._lock_revision(db, feature_id, revision_id)
    rev.pr_error = message
    if synced is not None:
        rev.work_branch = branch
        rev.work_file_sha, rev.work_hub_sha = synced
    await issues_svc.open_issue(
        db,
        kind=TlIssueKind.PR_CREATION_FAILED,
        feature_id=feature.id,
        revision_id=rev.id,
        detail={
            "key": str(rev.id),  # al massimo un'anomalia aperta per revisione
            "error": message,
            "branch": branch,
            "revision_number": rev.number,
        },
    )
    await db.commit()
    await db.refresh(rev)  # updated_at è calcolato dal DB: il chiamante serializza la revisione


async def record_unexpected_error(db: AsyncSession, revision_id: uuid.UUID) -> None:
    await db.rollback()
    rev = await db.get(TlFeatureRevision, revision_id)
    if rev is not None:
        rev.pr_error = UNEXPECTED_ERROR
        await db.commit()
        await db.refresh(rev)


def _publishable(rev: TlFeatureRevision, allow_open: bool) -> bool:
    if rev.status != TlRevisionStatus.APPROVED:
        return False
    allowed: tuple[str | None, ...] = (None, "closed", "open") if allow_open else (None, "closed")
    return rev.pr_state in allowed


async def publish_revision(
    db: AsyncSession,
    feature_id: uuid.UUID,
    revision_id: uuid.UUID,
    actor: User,
    client: TlGitClient,
    *,
    allow_open: bool = False,
) -> TlFeatureDetail:
    """Scrive il feature file sul branch della revisione e apre (o riusa) la PR. Idempotente.

    `allow_open=True` (solo dopo una nuova approvazione) consente di ripubblicare una revisione
    che ha già una PR aperta, ad esempio dopo un riallineamento: il branch viene riportato su
    main e il file riscritto; la PR resta la stessa.

    Nessun lock di riga durante le chiamate GitHub: lock advisory per revisione (409 se già in
    corso), stato validato e letto sotto lock di riga, commit, chiamate di rete, poi righe
    rilockate e ricontrollate per salvare l'esito. Su errore salva `pr_error`, apre l'anomalia
    `pr_creation_failed` (una sola per revisione) e rilancia l'eccezione originale.
    """
    async with _pr_advisory_lock(db, revision_id):
        # (b) validazione e lettura sotto lock di riga
        feature = await features_svc._lock_feature(db, feature_id)
        rev = await features_svc._lock_revision(db, feature_id, revision_id)
        if not _publishable(rev, allow_open):
            raise PublishNotAllowedError(str(revision_id))
        scope = await db.get(TlScope, feature.scope_id)
        assert scope is not None  # noqa: S101 - FK guarantees it
        # a revision with a working branch (import, reopen, migration) publishes on it
        branch = rev.work_branch or branch_name(feature, rev)
        if not (scope.repo_folder or "").strip():
            message = "L'ambito non ha una cartella del repository configurata"
            await _record_failure(db, feature_id, revision_id, message, branch)
            raise RepoFolderMissingError(str(scope.id))
        path = revision_file_path(scope, feature, rev)
        render, rows = await history.build_render(db, feature, rev)
        text_ = render_feature_file(render)
        message_ = commit_message(scope, feature, rev)
        title = pr_title(feature, rev)
        body = pr_body(feature, rev, [sc.tag for sc, _ in rows])
        known_base_sha = rev.base_commit_sha
        saved_file_sha = rev.work_file_sha
        republish = rev.pr_state == "open"
        known_pr_number = rev.pr_number
        await db.commit()  # rilascia i lock di riga prima della rete

        # (c) GitHub, senza lock di riga
        base = settings.tl_base_branch
        new_saved_sha: str | None = None  # repository sha when the file on the branch is the hub's
        hub_sha = blob_sha(text_)
        try:
            if republish and known_pr_number is not None:
                # The PR may have been merged on GitHub before the sync noticed it: do not touch
                # the branch or open a second PR. The sync will record the merge.
                if (await client.get_pull(known_pr_number)).state == "merged":
                    logger.info(
                        "La PR %s della revisione %s è già stata mergiata: nessuna ripubblicazione",
                        known_pr_number,
                        log_safe(revision_id),
                    )
                    return await features_svc.get_feature_detail(db, feature_id, actor.email)
            # a branch left by a feature that had this code before must not join this PR
            branch = await leftover_branch.free_branch(db, client, feature_id, revision_id, branch)
            base_sha = await client.head_sha(base)
            branch_existed = await client.branch_exists(branch)
            if not branch_existed:
                await client.create_branch(branch, base_sha)
            # Never reset the branch: it also holds the developers' step code. Only the feature
            # file is written, and not over an edit a developer made since the last sync (the
            # merge import records it as a `git` revision, like any edit after approval).
            existing = await client.get_file(path, branch)
            # A branch created just now is the base branch: the file there (one the person chose
            # to replace with this path) holds nobody's work on this revision yet.
            if existing is None or (
                existing.text != text_
                and (
                    not branch_existed
                    or (saved_file_sha is not None and existing.blob_sha == saved_file_sha)
                )
            ):
                await client.put_file(
                    path, text_, branch, message_, existing.blob_sha if existing else None
                )
                new_saved_sha = hub_sha
            elif existing.text == text_:
                new_saved_sha = existing.blob_sha
            pull = await client.find_open_pull(branch)
            if pull is None:
                pull = await client.create_pull(branch, base, title, body)
        except TlGitError as exc:
            synced = (new_saved_sha, hub_sha) if new_saved_sha is not None else None
            await _record_failure(db, feature_id, revision_id, exc.message, branch, synced)
            raise

        # (d) esito, righe rilockate e stato ricontrollato
        feature = await features_svc._lock_feature(db, feature_id)
        rev = await features_svc._lock_revision(db, feature_id, revision_id)
        if not _publishable(rev, allow_open):
            raise PublishNotAllowedError(str(revision_id))
        rev.pr_number = pull.number
        rev.pr_url = pull.url
        rev.pr_branch = branch
        rev.work_branch = branch
        if new_saved_sha is not None:
            rev.work_file_sha = new_saved_sha
            rev.work_hub_sha = hub_sha
            rev.work_path = path
        rev.pr_state = "open"
        rev.pr_error = None
        if not (branch_existed and known_base_sha):
            rev.base_commit_sha = base_sha
        if feature.git_path is None:
            feature.git_path = path
        await issues_svc.resolve_issues(
            db, kind=TlIssueKind.PR_CREATION_FAILED, revision_id=rev.id, actor=actor
        )
        history.record_event(
            db, feature.id, "tl.pr.updated" if republish else "tl.pr.created", actor,
            {
                "revision_id": str(rev.id),
                "revision_number": rev.number,
                "pr_number": pull.number,
                "pr_url": pull.url,
                "branch": branch,
                "path": path,
            },
        )
        await db.commit()
        await db.refresh(rev)
        await db.refresh(feature)
    return await features_svc.get_feature_detail(db, feature_id, actor.email)
