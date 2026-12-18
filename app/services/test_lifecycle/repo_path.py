"""Repository path of a feature file chosen by a person: format and uniqueness checks."""

from __future__ import annotations

import uuid

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_lifecycle import TlFeature

PATH_MAX = 500


class PathLockedError(Exception):
    """The feature is published: its file path can no longer change."""


class PathInUseError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def validate_repo_path(value: str) -> str:
    """Stripped relative `.feature` path, or `ValueError` with a message for the person."""
    path = (value or "").strip()
    if not path:
        raise ValueError("Il percorso è vuoto")
    if len(path) > PATH_MAX:
        raise ValueError(f"Il percorso supera {PATH_MAX} caratteri")
    if not path.endswith(".feature"):
        raise ValueError("Il percorso deve finire con .feature")
    if path.startswith("/"):
        raise ValueError("Il percorso deve essere relativo alla radice del repository")
    if any(ch in path for ch in "\\?#") or any(ord(ch) < 32 for ch in path):
        raise ValueError("Il percorso contiene caratteri non validi")
    if any(seg in ("", ".", "..") for seg in path.split("/")):
        raise ValueError("Il percorso contiene segmenti non validi")
    return path


async def path_in_use(
    db: AsyncSession, path: str, exclude_feature_id: uuid.UUID | None = None
) -> str | None:
    """Code of another feature whose file is at `path` (published, chosen or imported)."""
    stmt = select(TlFeature.code).where(
        or_(
            TlFeature.git_path == path,
            TlFeature.target_path == path,
            # an imported path counts only while it is still the feature's path
            and_(
                TlFeature.import_source["path"].astext == path,
                TlFeature.git_path.is_(None),
                TlFeature.target_path.is_(None),
            ),
        )
    )
    if exclude_feature_id is not None:
        stmt = stmt.where(TlFeature.id != exclude_feature_id)
    return (await db.execute(stmt.limit(1))).scalar_one_or_none()


def inside_root(path: str, root: str | None) -> bool:
    """`path` is under the scope root folder (any depth). True when the scope has no root."""
    prefix = (root or "").strip().strip("/")
    return not prefix or path.startswith(prefix + "/")


def subfolders(tree: list[str], root: str | None) -> list[str]:
    """Folders under `root` (relative to it, any depth) that hold at least one `.feature` file,
    from the blob paths of a repository tree. `""` stands for the root itself."""
    prefix = (root or "").strip().strip("/")
    if not prefix:
        return []
    found: set[str] = set()
    for path in tree:
        if not path.endswith(".feature") or not path.startswith(prefix + "/"):
            continue
        parts = path[len(prefix) + 1 :].split("/")[:-1]
        for depth in range(len(parts) + 1):
            found.add("/".join(parts[:depth]))
    return sorted(found, key=str.lower)
