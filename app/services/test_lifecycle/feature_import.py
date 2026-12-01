"""Creation of a feature from a feature file (uploaded or on Git), with a preview.

The preview writes nothing. The creation reads the file first (network, no transaction held),
then creates feature, draft and scenarios in one commit: a file that cannot be imported leaves
nothing behind. A Git file then gets its working branch, as with "Importa da Git".
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.test_lifecycle import TlFeature
from app.schemas.test_lifecycle import (
    TlExistingFeatureRef,
    TlFeatureImportCreate,
    TlImportFileSource,
    TlImportGitResult,
    TlImportPreview,
    TlImportPreviewRequest,
)
from app.services.test_lifecycle import features as features_svc
from app.services.test_lifecycle import history
from app.services.test_lifecycle.actors import resolve_actor
from app.services.test_lifecycle.branch_sync_rules import default_branch_name
from app.services.test_lifecycle.file_import import (
    ParsedImport,
    fill_revision,
    parse_import_text,
    read_git_source,
)
from app.services.test_lifecycle.git_import_file import _open_working_branch
from app.services.test_lifecycle.repo_path import PathInUseError, path_in_use


class ImportAlreadyInHub(Exception):  # noqa: N818
    """The file's `# qa-hub:` header names a feature that already exists."""

    def __init__(self, code: str, feature_id: uuid.UUID) -> None:
        super().__init__(code)
        self.code = code
        self.feature_id = feature_id


async def _read(
    db: AsyncSession, src: TlImportFileSource, client_factory: Any
) -> tuple[ParsedImport, dict[str, Any]]:
    """Parsed file and the `import_source` it would leave on the feature."""
    now = datetime.now(UTC).isoformat()
    if src.source == "upload":
        data = await parse_import_text(db, src.content or "")
        return data, {"origin": "upload", "filename": src.filename, "imported_at": now}
    url = (src.url or "").strip()
    branch, path, file = await read_git_source(client_factory(), url)
    data = await parse_import_text(db, file.text)
    return data, {
        "url": url,
        "branch": branch,
        "path": path,
        "blob_sha": file.blob_sha,
        "imported_at": now,
    }


async def _existing(db: AsyncSession, code: str | None) -> TlExistingFeatureRef | None:
    if not code:
        return None
    row = (
        await db.execute(select(TlFeature.id, TlFeature.code).where(TlFeature.code == code))
    ).first()
    return TlExistingFeatureRef(id=row.id, code=row.code) if row else None


async def preview_import(
    db: AsyncSession, req: TlImportPreviewRequest, client_factory: Any
) -> TlImportPreview:
    await resolve_actor(db, req.actor_email)  # 403 before the network
    await db.rollback()
    data, source = await _read(db, req, client_factory)
    existing = await _existing(db, data.header_code)
    await db.rollback()
    return TlImportPreview(
        title=data.parsed.title,
        test_type=data.test_type,
        scenarios=[sc.title for sc in data.parsed.scenarios],
        ignored_tags=data.ignored_tags,
        has_header=existing is not None,  # a code the hub doesn't know is no header
        source_path=source.get("path"),
        existing_feature=existing,
    )


async def create_from_file(
    db: AsyncSession, data: TlFeatureImportCreate, client_factory: Any
) -> TlImportGitResult:
    await resolve_actor(db, data.actor_email)  # 403 before the network
    await db.rollback()
    parsed, source = await _read(db, data, client_factory)
    existing = await _existing(db, parsed.header_code)
    if existing is not None:
        raise ImportAlreadyInHub(existing.code, existing.id)
    # the path the feature will own: the chosen one, else the Git file's own path
    owned_path = data.target_path or source.get("path")
    if owned_path:
        other = await path_in_use(db, owned_path)
        if other is not None:
            raise PathInUseError(other)
    epic_entries = await features_svc.scope_epic_entries(db, data.scope_id)

    feature, rev, scope, actor = await features_svc.insert_feature(db, data, epic_entries)
    _replaced, imported = await fill_revision(db, feature, rev, scope, parsed)
    if data.test_type:
        feature.test_type = data.test_type  # the person's choice wins over the file's
    feature.import_source = source
    feature.target_path = data.target_path
    if data.source == "git":
        rev.work_branch = default_branch_name(feature.code, rev.number)
        if source["branch"] == settings.tl_base_branch:
            # the working branch starts from the base branch, which already holds this file:
            # recorded as synced there, so a different chosen path moves it at the first push
            rev.work_path = source["path"]
            rev.work_file_sha = source["blob_sha"]
    history.record_event(
        db,
        feature.id,
        "tl.feature.imported",
        actor,
        {
            "source": data.source,
            "filename": source.get("filename"),
            "url": source.get("url"),
            "path": source.get("path"),
            "scenarios": imported,
        },
    )
    await db.commit()
    feature_id, revision_id = feature.id, rev.id
    if data.source == "git":
        await _open_working_branch(db, feature_id, revision_id, data.actor_email, client_factory())
    db.expunge_all()
    detail = await features_svc.get_feature_detail(db, feature_id, data.actor_email)
    return TlImportGitResult(feature=detail, ignored_tags=parsed.ignored_tags, replaced=0)
