"""Read side of the APIM map: code model + live dump merged on request, linked to the EA Map."""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.ea import EaNode
from app.models.ea_apim import EaApimModel, EaApimRun
from app.services.ea.apim.config import ENVS, INFRA_REPO, RUN_KINDS
from app.services.ea.apim.link import MapNode, annotate
from app.services.ea.apim.merge import merge_env

logger = structlog.get_logger(__name__)

# merge result per (env, code updated_at, live updated_at): the live policies are re-analysed
# only when one of the two sides changes
_CACHE: dict[tuple[str, datetime | None, datetime | None], dict[str, Any]] = {}
_CACHE_MAX = 6


def _cached_merge(env: str, code: EaApimModel | None, live: EaApimModel | None) -> dict[str, Any]:
    key = (env, code.updated_at if code else None, live.updated_at if live else None)
    hit = _CACHE.get(key)
    if hit is None:
        empty: dict[str, Any] = {"apis": [], "products": {}, "services": {}}
        hit = merge_env(env, code.data if code else empty, live.data if live else None)
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = hit
    return copy.deepcopy(hit)


async def _map_nodes(db: AsyncSession) -> dict[str, MapNode]:
    rows = await db.execute(
        select(EaNode.id, EaNode.kind, EaNode.name, EaNode.parent_id).where(
            EaNode.status == "active"
        )
    )
    return {i: MapNode(i, k, n, p) for i, k, n, p in rows}


async def last_runs(db: AsyncSession) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for kind in RUN_KINDS:
        run = await db.scalar(
            select(EaApimRun)
            .where(EaApimRun.kind == kind)
            .order_by(EaApimRun.started_at.desc())
            .limit(1)
        )
        out[kind] = run_out(run)
    return out


def run_out(run: EaApimRun | None) -> dict[str, Any] | None:
    if run is None:
        return None
    return {
        "id": str(run.id),
        "kind": run.kind,
        "trigger": run.trigger,
        "triggered_by": run.triggered_by,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "status": run.status,
        "stats": run.stats or {},
        "error": run.error,
    }


async def apim_view(db: AsyncSession, env: str) -> dict[str, Any]:
    try:
        code = await db.get(EaApimModel, (env, "code"))
        live = await db.get(EaApimModel, (env, "live"))
        view = _cached_merge(env, code, live)
        annotate(view, await _map_nodes(db))
        view["meta"] = {
            "env": env,
            "code_updated_at": code.updated_at if code else None,
            "code_commit": ((code.versions or {}).get(INFRA_REPO) if code else None),
            "repos": len(code.versions or {}) if code else 0,
            "live_updated_at": live.updated_at if live else None,
            "live_enabled": settings.ea_apim_live_enabled,
            "runs": await last_runs(db),
        }
        if not view["apis"]:
            logger.info("ea_apim view: no data yet", env=env)
        return view
    except Exception:
        logger.exception("ea_apim apim_view failed", env=env)
        raise


async def component_apis(db: AsyncSession, node_id: str) -> list[dict[str, Any]]:
    """APIs and products that expose a component, in every environment."""
    try:
        out: list[dict[str, Any]] = []
        nodes = await _map_nodes(db)
        for env in ENVS:
            code = await db.get(EaApimModel, (env, "code"))
            live = await db.get(EaApimModel, (env, "live"))
            if code is None and live is None:
                continue
            view = _cached_merge(env, code, live)
            annotate(view, nodes)
            for a in view["apis"]:
                if node_id not in a["components"]:
                    continue
                out.append(
                    {
                        "env": env,
                        "id": a["id"],
                        "title": a.get("title") or a.get("name"),
                        "path": a.get("path"),
                        "ver": a.get("ver"),
                        "products": a["products"],
                        "srcs": a["srcs"],
                        "diff": a["diff"],
                        "defined_here": a.get("repo") == node_id,
                    }
                )
        return out
    except Exception:
        logger.exception("ea_apim component_apis failed", node_id=node_id)
        raise
