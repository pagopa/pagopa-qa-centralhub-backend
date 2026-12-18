"""Live job of the APIM map: read-only dump of the three APIMs via ARM.

Ported from the ``apim-map`` tool (``tools/collect_apim.py``): named values (secret and Key
Vault ones without their value), backends, current APIs with operations and policies, products
with their APIs, global policy. Only GET calls. Authentication is the pod's workload identity
(``DefaultAzureCredential``) instead of the ``az`` CLI (docs/ea-map/DESIGN-apim.md §7).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import httpx
import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.models.ea_apim import EaApimModel
from app.services.ea.apim.config import ARM_API_VERSION, ARM_BASE, ARM_SCOPE, ENVS
from app.services.ea.apim.mask import mask_data
from app.services.ea.apim.runs import finish_run, now

logger = structlog.get_logger(__name__)

CONCURRENCY = 12
_RETRY = (429, 500, 502, 503, 504)
_TIMEOUT = httpx.Timeout(60.0, connect=10.0)


class LiveError(RuntimeError):
    """The APIM could not be read."""


class SecretLeakError(LiveError):
    """A secret named value would have been stored: nothing is saved."""


def apim_name(env: str) -> str:
    return f"pagopa-{env[0]}-apim"


def apim_rg(env: str) -> str:
    return f"pagopa-{env[0]}-api-rg"


def subscriptions() -> dict[str, str]:
    """``EA_APIM_LIVE_SUBSCRIPTIONS`` ("dev=<id>,uat=<id>,prod=<id>") → {env: id}."""
    out: dict[str, str] = {}
    for part in settings.ea_apim_live_subscriptions.split(","):
        env, _, sub = part.strip().partition("=")
        if env.strip() in ENVS and sub.strip():
            out[env.strip()] = sub.strip()
    return out


TokenProvider = Callable[[], Awaitable[str]]


async def workload_identity_token() -> str:
    from azure.identity.aio import DefaultAzureCredential

    async with DefaultAzureCredential() as cred:
        tok = await cred.get_token(ARM_SCOPE)
        return tok.token


class ApimReader(Protocol):
    async def dump(self, env: str, subscription: str) -> dict[str, Any]: ...


class ArmApimReader:
    def __init__(
        self,
        token: TokenProvider = workload_identity_token,
        client: httpx.AsyncClient | None = None,
    ):
        self._token_provider = token
        self._client = client or httpx.AsyncClient(timeout=_TIMEOUT)
        self._token: str | None = None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get_url(
        self, url: str, params: dict[str, str] | None = None, ok404: bool = False
    ) -> Any:
        if self._token is None:
            self._token = await self._token_provider()
        for attempt in range(6):
            try:
                resp = await self._client.get(
                    url, params=params, headers={"Authorization": f"Bearer {self._token}"}
                )
            except httpx.HTTPError as exc:
                raise LiveError(f"ARM non raggiungibile: {exc}") from exc
            if resp.status_code == 404 and ok404:
                return None
            if resp.status_code in _RETRY:
                await asyncio.sleep(min(2**attempt, 30))
                continue
            if resp.status_code in (401, 403):
                raise LiveError(
                    f"Accesso negato all'APIM (HTTP {resp.status_code}): manca il ruolo Reader?"
                )
            if resp.status_code != 200:
                raise LiveError(f"ARM: HTTP {resp.status_code}")
            return resp.json()
        raise LiveError("ARM: troppi tentativi")

    async def dump(self, env: str, subscription: str) -> dict[str, Any]:
        base = (
            f"{ARM_BASE}/subscriptions/{subscription}/resourceGroups/{apim_rg(env)}"
            f"/providers/Microsoft.ApiManagement/service/{apim_name(env)}"
        )
        q = {"api-version": ARM_API_VERSION}
        self._token = None  # a fresh token per APIM: one dump can take minutes
        sem = asyncio.Semaphore(CONCURRENCY)

        async def get(path: str, extra: dict[str, str] | None = None, ok404: bool = False) -> Any:
            async with sem:
                return await self._get_url(base + path, {**q, **(extra or {})}, ok404)

        async def list_all(path: str) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            r = await get(path)
            while True:
                out += r.get("value", [])
                nxt = r.get("nextLink")
                if not nxt:
                    return out
                async with sem:
                    r = await self._get_url(nxt)

        async def policy(path: str) -> str | None:
            r = await get(path + "/policies/policy", {"format": "rawxml"}, ok404=True)
            return r["properties"]["value"] if r else None

        nvs = []
        for n in await list_all("/namedValues"):
            p = n.get("properties") or {}
            secret = bool(p.get("secret")) or bool(p.get("keyVault"))
            nvs.append(
                {
                    "name": n["name"],
                    "displayName": p.get("displayName"),
                    "secret": secret,
                    "keyVault": bool(p.get("keyVault")),
                    "value": None if secret else p.get("value"),
                }
            )
        backends = [
            {
                "id": b["name"],
                "url": (b.get("properties") or {}).get("url"),
                "protocol": (b.get("properties") or {}).get("protocol"),
                "title": (b.get("properties") or {}).get("title"),
            }
            for b in await list_all("/backends")
        ]
        apis = [
            a for a in await list_all("/apis") if (a.get("properties") or {}).get("isCurrent", True)
        ]
        products = await list_all("/products")

        async def api_detail(a: dict[str, Any]) -> dict[str, Any]:
            aid, p = a["name"], a.get("properties") or {}
            ops = await list_all(f"/apis/{aid}/operations")
            op_policies = await asyncio.gather(
                *(policy(f"/apis/{aid}/operations/{o['name']}") for o in ops)
            )
            return {
                "id": aid,
                "name": p.get("displayName"),
                "path": p.get("path"),
                "serviceUrl": p.get("serviceUrl"),
                "apiVersion": p.get("apiVersion"),
                "revision": p.get("apiRevision"),
                "type": p.get("type") or p.get("apiType"),
                "sub": p.get("subscriptionRequired"),
                "policy": await policy(f"/apis/{aid}"),
                "operations": [
                    {
                        "id": o["name"],
                        "method": (o.get("properties") or {}).get("method"),
                        "url": (o.get("properties") or {}).get("urlTemplate"),
                        "policy": pol,
                    }
                    for o, pol in zip(ops, op_policies, strict=True)
                ],
            }

        async def product_detail(pr: dict[str, Any]) -> dict[str, Any]:
            pid, p = pr["name"], pr.get("properties") or {}
            return {
                "id": pid,
                "title": p.get("displayName"),
                "state": p.get("state"),
                "sub": p.get("subscriptionRequired"),
                "apis": [x["name"] for x in await list_all(f"/products/{pid}/apis")],
            }

        api_out = await asyncio.gather(*(api_detail(a) for a in apis))
        prod_out = await asyncio.gather(*(product_detail(p) for p in products))
        return {
            "env": env,
            "apim": apim_name(env),
            "named_values": nvs,
            "backends": backends,
            "global_policy": await policy(""),
            "apis": list(api_out),
            "products": list(prod_out),
        }


def check_no_secrets(dump: dict[str, Any]) -> None:
    leaked = [
        n["name"] for n in dump.get("named_values") or [] if n.get("secret") and n.get("value")
    ]
    if leaked:
        raise SecretLeakError(f"Valori segreti nei dati: {leaked}")


async def run_live(
    run_id: uuid.UUID, reader: ApimReader, session_factory: async_sessionmaker[AsyncSession]
) -> dict[str, Any]:
    """Execute a registered live run: one dump per configured environment."""
    log = logger.bind(run_id=str(run_id))
    subs = subscriptions()
    stats: dict[str, Any] = {"envs": {}, "errors": {}}
    try:
        for env in ENVS:
            sub = subs.get(env)
            if not sub:
                stats["errors"][env] = "Subscription non configurata"
                continue
            try:
                dump = await reader.dump(env, sub)
                check_no_secrets(dump)
            except LiveError as exc:
                stats["errors"][env] = str(exc)
                continue
            masked = mask_data(dump)
            stats["envs"][env] = {
                "apis": len(masked["apis"]),
                "products": len(masked["products"]),
                "named_values": len(masked["named_values"]),
            }
            async with session_factory() as db:
                row = await db.get(EaApimModel, (env, "live"))
                versions = {"apim": masked["apim"], "read_at": now().isoformat()}
                if row is None:
                    db.add(
                        EaApimModel(
                            env=env, source="live", data=masked, versions=versions, run_id=run_id
                        )
                    )
                else:
                    row.data, row.versions, row.run_id, row.updated_at = (
                        masked,
                        versions,
                        run_id,
                        now(),
                    )
                await db.commit()
        ok = len(stats["envs"])
        status = "success" if not stats["errors"] else ("partial" if ok else "failed")
        error = "; ".join(f"{e}: {m}" for e, m in stats["errors"].items()) or None
        async with session_factory() as db:
            await finish_run(db, run_id, status=status, stats=stats, error=error)
        log.info("ea_apim_live_run_done", status=status, envs=ok)
        return {"run_id": str(run_id), "status": status}
    except Exception as exc:
        log.exception("ea_apim_live_run_failed")
        async with session_factory() as db:
            await finish_run(db, run_id, status="failed", stats=stats, error=str(exc)[:500])
        raise
