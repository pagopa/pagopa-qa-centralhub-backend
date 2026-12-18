"""Code job of the APIM map: GitHub → per-repository extracts → code model per environment.

Repositories come from the EA Map (pagopa-infra plus the active components, whose id is the
repository name), never from a hand-written list. A repository is re-read only when it was
pushed after its snapshot or the extractor changed (docs/ea-map/DESIGN-apim.md §4).
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.ea import EaNode
from app.models.ea_apim import EaApimModel, EaApimRepoSnapshot
from app.services.ea.apim.config import ENVS, EXTRACTOR_VERSION, INFRA_REPO, MAX_FILE_PASSES
from app.services.ea.apim.extract import extract_repo, wanted_paths
from app.services.ea.apim.hcl import FileSet
from app.services.ea.apim.mask import mask_data
from app.services.ea.apim.model import build_env
from app.services.ea.apim.runs import finish_run, now
from app.services.ea.sync.sources import GitHubSource, RepoInfo, SourceError

logger = structlog.get_logger(__name__)

CONCURRENCY = 8


@dataclass
class _Repo:
    name: str
    extract: dict[str, Any] | None = None
    snapshot: dict[str, Any] | None = None  # values for ea_apim_repo_snapshots when re-read
    reused: bool = False
    error: str | None = None
    skipped: str | None = None


@dataclass
class _Collected:
    repos: dict[str, _Repo] = field(default_factory=dict)


async def _repos_in_scope(db: AsyncSession) -> list[str]:
    components = await db.scalars(
        select(EaNode.id).where(EaNode.kind == "component", EaNode.status == "active")
    )
    return [INFRA_REPO, *sorted(c for c in components if c != INFRA_REPO)]


def _extract(repo: str, files: dict[str, str]) -> tuple[dict[str, Any], set[str]]:
    fs = FileSet(files)
    return extract_repo(repo, fs), fs.missing


async def _read_repo(
    repo: str, info: RepoInfo, snap: EaApimRepoSnapshot | None, github: GitHubSource
) -> _Repo:
    out = _Repo(repo)
    current = snap is not None and snap.extractor_version == EXTRACTOR_VERSION
    if (
        current
        and snap is not None
        and info.pushed_at is not None
        and snap.fetched_at >= info.pushed_at
    ):
        out.extract, out.reused = snap.extracted, True
        return out
    tree = await github.get_tree(repo, info.default_branch)
    if current and snap is not None and snap.head_sha == tree.sha:
        out.extract, out.reused = snap.extracted, True
        return out
    wanted = wanted_paths(repo, tree.paths)
    files = await github.get_files(repo, info.default_branch, wanted) if wanted else {}
    extract, missing = await asyncio.to_thread(_extract, repo, files)
    in_tree = set(tree.paths)
    for _ in range(MAX_FILE_PASSES - 1):
        fetch = sorted(p for p in missing if p in in_tree and p not in files)
        if not fetch:
            break
        files = {**files, **await github.get_files(repo, info.default_branch, fetch)}
        extract, missing = await asyncio.to_thread(_extract, repo, files)
    extract["unresolved_files"] = sorted(missing)[:50]
    extract["truncated"] = tree.truncated
    masked: dict[str, Any] = mask_data(extract)
    out.extract = masked
    out.snapshot = {
        "default_branch": info.default_branch,
        "head_sha": tree.sha,
        "extractor_version": EXTRACTOR_VERSION,
        "extracted": masked,
        "errors": masked.get("errors") or {},
        "fetched_at": now(),
    }
    return out


async def collect(
    repos: list[str],
    snapshots: dict[str, EaApimRepoSnapshot],
    listing: dict[str, RepoInfo],
    github: GitHubSource,
) -> _Collected:
    sem = asyncio.Semaphore(CONCURRENCY)
    collected = _Collected()

    async def one(repo: str) -> None:
        snap = snapshots.get(repo)
        info = listing.get(repo)
        if info is None:
            r = _Repo(repo, skipped="Repository non visibile al token GitHub")
            if snap is not None:
                r.extract = snap.extracted
            collected.repos[repo] = r
            return
        async with sem:
            try:
                collected.repos[repo] = await _read_repo(repo, info, snap, github)
            except SourceError as exc:
                r = _Repo(repo, error=str(exc))
                if snap is not None:
                    r.extract = snap.extracted  # keep the last known picture
                collected.repos[repo] = r

    await asyncio.gather(*(one(r) for r in repos))
    return collected


async def run_code(
    run_id: uuid.UUID, github: GitHubSource, session_factory: async_sessionmaker[AsyncSession]
) -> dict[str, Any]:
    """Execute a registered code run end to end and close it."""
    log = logger.bind(run_id=str(run_id))
    try:
        async with session_factory() as db:
            repos = await _repos_in_scope(db)
            snapshots = {s.repo: s for s in await db.scalars(select(EaApimRepoSnapshot))}
        try:
            listing = {r.name: r for r in await github.list_repos()}
        except SourceError as exc:
            async with session_factory() as db:
                await finish_run(db, run_id, status="failed", stats={}, error=str(exc))
            return {"run_id": str(run_id), "status": "failed", "error": str(exc)}
        collected = await collect(repos, snapshots, listing, github)
        extracts = {n: r.extract for n, r in collected.repos.items() if r.extract is not None}
        errors = {n: r.error for n, r in collected.repos.items() if r.error}
        stats: dict[str, Any] = {
            "repos": len(repos),
            "read": sum(1 for r in collected.repos.values() if r.snapshot),
            "reused": sum(1 for r in collected.repos.values() if r.reused),
            "skipped": sorted(n for n, r in collected.repos.items() if r.skipped),
            "errors": errors,
            "unresolved_files": {
                n: len(e.get("unresolved_files") or [])
                for n, e in extracts.items()
                if e.get("unresolved_files")
            },
            "parse_errors": {
                n: len(e.get("errors") or {}) for n, e in extracts.items() if e.get("errors")
            },
        }
        versions = {
            n: (r.snapshot or {}).get("head_sha")
            or (snapshots[n].head_sha if n in snapshots else None)
            for n, r in collected.repos.items()
        }
        async with session_factory() as db:
            for n, r in collected.repos.items():
                if r.snapshot is None:
                    continue
                row = await db.get(EaApimRepoSnapshot, n)
                if row is None:
                    db.add(EaApimRepoSnapshot(repo=n, **r.snapshot))
                else:
                    for k, v in r.snapshot.items():
                        setattr(row, k, v)
            for env in ENVS:
                model = build_env(extracts, env)
                stats[f"apis_{env}"] = len(model["apis"])
                stats[f"products_{env}"] = len(model["products"])
                row_m = await db.get(EaApimModel, (env, "code"))
                if row_m is None:
                    db.add(
                        EaApimModel(
                            env=env, source="code", data=model, versions=versions, run_id=run_id
                        )
                    )
                else:
                    row_m.data, row_m.versions, row_m.run_id, row_m.updated_at = (
                        model,
                        versions,
                        run_id,
                        now(),
                    )
            await db.commit()
            status = "partial" if errors else "success"
            error = f"{len(errors)} repository non letti" if errors else None
            await finish_run(db, run_id, status=status, stats=stats, error=error)
        log.info("ea_apim_code_run_done", status=status, read=stats["read"], reused=stats["reused"])
        return {"run_id": str(run_id), "status": status}
    except Exception as exc:
        log.exception("ea_apim_code_run_failed")
        async with session_factory() as db:
            await finish_run(db, run_id, status="failed", stats={}, error=str(exc)[:500])
        raise
