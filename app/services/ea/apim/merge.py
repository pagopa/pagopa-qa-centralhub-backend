"""Code model + live APIM dump → one view with sources and code-vs-deployed differences.

Ported from the ``apim-map`` tool (``tools/merge_live.py``) without the AKS part (out of scope,
docs/ea-map/DESIGN-apim.md §11). Without a live dump (live reading off or never run) the view is
the code alone: sources ``terraform``/``helm``, no differences. Computed at read time and never
stored, so differences always compare the latest data of both sides.
"""

from __future__ import annotations

import re
from typing import Any

from app.services.ea.apim.policy import analyse_policy, classify, seg1

NV_RE = re.compile(r"\{\{([^}]+)\}\}")
_PLACEHOLDER = re.compile(r"https?://(localhost|127\.0\.0\.1)(:\d+)?(/|$)")
_ORDER = {"terraform": 0, "helm": 1, "live": 2}
AZ_REF = "Terraform: riferimento a risorsa Azure"


def norm(url: str | None) -> Any:
    if not url:
        return url
    m = re.match(r"(https?)://([^/:?#]+)(:\d+)?(.*)$", url)
    if not m:
        return url.rstrip("/")
    return f"{m.group(1)}://{m.group(2).lower()}{m.group(3) or ''}{m.group(4).rstrip('/')}"


def _key(url: str | None) -> Any:
    return norm(url) if url else ("mock",)


class _Live:
    """Named values, backends and APIs of one live APIM dump."""

    def __init__(self, apim: dict[str, Any] | None) -> None:
        self.apim = apim
        self.nv: dict[str, dict[str, Any]] = {}
        self.backends: dict[str, str | None] = {}
        self.used_nv: dict[str, dict[str, Any] | None] = {}
        if apim is None:
            return
        for n in apim.get("named_values") or []:
            for k in {n["name"], n.get("displayName") or n["name"]}:
                self.nv[k] = n
        self.backends = {b["id"]: b.get("url") for b in apim.get("backends") or []}

    def resolve(self, url: str | None) -> tuple[str | None, list[str]]:
        if not url or self.apim is None:
            return url, []
        used: list[str] = []
        for _ in range(4):
            names = NV_RE.findall(url)
            if not names:
                break
            for n in names:
                v = self.nv.get(n)
                used.append(n)
                self.used_nv[n] = v
                if v and not v["secret"] and v.get("value") is not None:
                    url = url.replace("{{" + n + "}}", v["value"])
            if NV_RE.findall(url) == names:
                break
        return url, used

    def targets(self, a: dict[str, Any]) -> tuple[list[dict[str, Any]], set[str], list[str]]:
        ts: list[dict[str, Any]] = []
        flags: set[str] = set()
        sends: list[str] = []
        pols = [("api", None, a.get("policy"))] + [
            ("operation", o["id"], o.get("policy")) for o in a.get("operations") or []
        ]
        for scope, op, xml in pols:
            r = analyse_policy(xml)
            for u in r["base_urls"]:
                ts.append({"url": u, "src": "policy", "scope": scope, "op": op})
            for bid in r["backend_ids"]:
                ts.append(
                    {
                        "url": self.backends.get(bid) or f"backend:{bid}",
                        "src": "backend-id",
                        "scope": scope,
                        "op": op,
                    }
                )
            for f in ("mock", "conditional", "rewrite", "dynamic"):
                if r[f]:
                    flags.add(f)
            sends += r["send_requests"]
        su = a.get("serviceUrl")
        api_level = any(t["scope"] == "api" for t in ts)
        placeholder = bool(su) and bool(_PLACEHOLDER.match(su or ""))
        # serviceUrl is only used when no set-backend-service applies: an API-level policy
        # backend (or a localhost placeholder) makes it dead configuration.
        if su and not api_level and not placeholder:
            ts.insert(0, {"url": su, "src": "service_url", "scope": "api", "op": None})
        if not ts and "mock" in flags:
            ts.append({"url": None, "src": "mock", "scope": "api", "op": None})
        return ts, flags, sends


def service_for(
    url: str | None, src: str, static_svc: dict[str, Any] | None = None
) -> tuple[str, dict[str, Any], str]:
    """(service id, service, kind) of a resolved backend URL."""
    if src == "mock":
        return "mock", {"kind": "mock", "label": "Risposta mock (policy)"}, "mock"
    c = classify(url or "")
    kind = c["kind"]
    host = c.get("host")
    path = c.get("path") or "/"
    if kind == "named-value":
        n = c["named_value"]
        return f"nv:{n}", {"kind": kind, "label": "{{" + n + "}}", "nv": n}, kind
    if kind == "aks":
        s1 = seg1(path)
        verified = bool(static_svc and static_svc.get("verified"))
        label = (static_svc or {}).get("label") if verified else (s1 or host)
        return (
            f"aks:{host}/{s1}",
            {
                "kind": "aks",
                "label": label,
                "host": host,
                "cluster": c.get("aks_domain"),
                "path1": s1,
            },
            kind,
        )
    if kind == "ip":
        return f"ip:{host}", {"kind": "ip", "label": host, "host": host}, kind
    if kind in ("appservice", "function", "storage", "containerapp", "azure"):
        name = c.get("service") or host
        return (
            f"{kind}:{name}",
            {"kind": kind, "label": name, "host": host, "rtype": c.get("resource_type")},
            kind,
        )
    h = host or url or "?"
    return f"{kind}:{h}", {"kind": kind, "label": h, "host": host}, kind


def _live_summary(la: dict[str, Any]) -> dict[str, Any]:
    return {
        "path": la.get("path"),
        "ver": la.get("apiVersion"),
        "rev": la.get("revision"),
        "title": la.get("name"),
        "sub": la.get("sub"),
        "ops": len(la.get("operations") or []),
        "serviceUrl": la.get("serviceUrl"),
    }


def merge_env(  # noqa: C901 - a faithful port of the tool's single pass
    env: str, code: dict[str, Any], apim: dict[str, Any] | None
) -> dict[str, Any]:
    live = _Live(apim)
    has_live = apim is not None
    services: dict[str, dict[str, Any]] = {}

    def put_service(
        sid: str, sv: dict[str, Any], src: str, static_svc: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        cur = services.setdefault(sid, {**sv, "srcs": [], "diff": []})
        if static_svc:
            for k in (
                "repo",
                "chart",
                "ns",
                "image",
                "tag",
                "values",
                "ingress",
                "verified",
                "rtype",
            ):
                if static_svc.get(k) is not None and cur.get(k) is None:
                    cur[k] = static_svc[k]
            if static_svc.get("verified") and static_svc.get("label"):
                cur["label"] = static_svc["label"]
            if static_svc.get("verified") and "helm" not in cur["srcs"]:
                cur["srcs"].append("helm")
        if src not in cur["srcs"]:
            cur["srcs"].append(src)
        return cur

    live_apis: list[dict[str, Any]] = (apim or {}).get("apis") or []
    live_products: list[dict[str, Any]] = (apim or {}).get("products") or []
    live_by_name = {a["id"]: a for a in live_apis}
    prod_live = {p["id"]: p for p in live_products}
    api_products_live: dict[str, set[str]] = {}
    for p in live_products:
        for aid in p.get("apis") or []:
            api_products_live.setdefault(aid, set()).add(p["id"])
    live_by_pv: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
    for x in live_apis:
        live_by_pv.setdefault((x.get("path"), x.get("apiVersion") or None), []).append(x)

    def build_target(
        url_raw: str | None,
        src: str,
        scope: str,
        op: str | None,
        origin: str,
        static_svc: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url, used = live.resolve(url_raw)
        sid, sv, kind = service_for(url, src, static_svc)
        put_service(sid, sv, origin, static_svc)
        return {
            "url": url,
            "raw": url_raw if url_raw != url else None,
            "kind": kind,
            "src": src,
            "scope": scope,
            "op": op,
            "svc": sid,
            "srcs": [origin],
            "nv": used or None,
        }

    seen_live: set[str] = set()

    def find_live(a: dict[str, Any], allow_seen: bool = False) -> dict[str, Any] | None:
        def ok(x: str) -> bool:
            return allow_seen or x not in seen_live

        for n in (a["name"], f"{a['name']}-{a['ver']}" if a["ver"] else None):
            if n and n in live_by_name and ok(n):
                return live_by_name[n]
        if a["path"] and "${" not in a["path"]:
            c = [x for x in live_by_pv.get((a["path"], a["ver"] or None), []) if ok(x["id"])]
            if len(c) == 1:
                return c[0]
        return None

    first_file: dict[str, str | None] = {}
    out_apis: list[dict[str, Any]] = []
    for a in code["apis"]:
        la = find_live(a) if has_live else None
        dup = None
        if has_live and not la:
            la = find_live(a, allow_seen=True)
            if la:
                dup = first_file.get(la["id"])
        if la and la["id"] not in first_file:
            first_file[la["id"]] = a["file"]
        ts = [
            build_target(
                t["url"], t["src"], t["scope"], t["op"], "terraform", code["services"].get(t["svc"])
            )
            for t in a["targets"]
        ]
        diff: list[str] = []
        srcs = ["terraform"]
        flags = set(a["flags"])
        sends = list(a["side"])
        api_products = set(a["products"])
        live_info = None
        if dup is not None:
            diff.append(f"API definita più volte nel codice: anche in {dup}")
        if la:
            seen_live.add(la["id"])
            srcs.append("live")
            lts, lflags, lsends = live.targets(la)
            live_urls: dict[Any, list[dict[str, Any]]] = {}
            for lt in lts:
                nt = build_target(lt["url"], lt["src"], lt["scope"], lt["op"], "live")
                live_urls.setdefault(_key(nt["url"]), []).append(nt)
            for t in ts:
                m = re.search(r"\{\{az:[^}]*:([^:}]+)\}\}", t["url"] or "")
                if not m:
                    continue
                key = m.group(1).replace("-", "").lower()
                for k in live_urls:
                    if isinstance(k, str) and re.match(
                        r"https?://" + re.escape(key), k.replace("-", "")
                    ):
                        t["url"] = live_urls[k][0]["url"]
                        t["raw"] = t["raw"] or AZ_REF
                        sid, sv, kind = service_for(t["url"], t["src"])
                        t["svc"], t["kind"] = sid, kind
                        put_service(sid, sv, "terraform")
                        break
            static_urls = {_key(t["url"]) for t in ts}
            for t in ts:
                if _key(t["url"]) in live_urls:
                    t["srcs"].append("live")
                    if "live" not in services[t["svc"]]["srcs"]:
                        services[t["svc"]]["srcs"].append("live")
                else:
                    diff.append(f"Backend nel codice ma non nel deployato: {t['url'] or 'mock'}")
            for k, lst in live_urls.items():
                if k not in static_urls:
                    ts.extend(lst)
                    diff.append(f"Backend solo nel deployato: {lst[0]['url'] or 'mock'}")
            flags |= lflags
            sends = sorted(set(sends) | set(lsends))
            lp = api_products_live.get(la["id"], set())
            for pid_ in sorted(lp - api_products):
                diff.append(f"Nel prodotto {pid_} solo nel deployato")
            for pid_ in sorted(api_products - lp):
                diff.append(f"Nel prodotto {pid_} solo nel codice")
            api_products |= lp
            if a["path"] and "${" not in a["path"] and la.get("path") != a["path"]:
                diff.append(f"Path diverso: codice /{a['path']}, deployato /{la.get('path')}")
            live_info = _live_summary(la)
        elif has_live:
            diff.append("API definita nel codice ma assente dall'APIM")
        uniq: list[dict[str, Any]] = []
        seen: dict[tuple[Any, ...], dict[str, Any]] = {}
        for t in ts:
            k = (norm(t["url"]), t["scope"], t["op"])
            if k in seen:
                for s in t["srcs"]:
                    if s not in seen[k]["srcs"]:
                        seen[k]["srcs"].append(s)
                continue
            seen[k] = t
            uniq.append(t)
        if len({t["url"] for t in uniq}) > 1:
            flags.add("multi-backend")
        na = {
            **a,
            "targets": uniq,
            "srcs": srcs,
            "diff": diff,
            "flags": sorted(flags),
            "side": sends,
            "products": sorted(api_products),
            "live": live_info,
        }
        if la and "${" in (a["path"] or ""):
            na["path"] = la.get("path")
            na["ver"] = la.get("apiVersion")
        if la and "${" in (a["title"] or ""):
            na["title"] = la.get("name")
        if la and "${" in str(a["sub"]):
            na["sub"] = la.get("sub")
        out_apis.append(na)

    # APIs only in the live APIM
    for la in live_apis:
        if la["id"] in seen_live:
            continue
        lts, lflags, lsends = live.targets(la)
        lt_out = [build_target(lt["url"], lt["src"], lt["scope"], lt["op"], "live") for lt in lts]
        uniq_live: list[dict[str, Any]] = []
        seen_keys: set[tuple[Any, ...]] = set()
        for t in lt_out:
            k = (norm(t["url"]), t["scope"], t["op"])
            if k not in seen_keys:
                seen_keys.add(k)
                uniq_live.append(t)
        if len({t["url"] for t in uniq_live}) > 1:
            lflags.add("multi-backend")
        out_apis.append(
            {
                "id": f"{env}:live:{la['id']}",
                "name": la["id"],
                "title": la.get("name"),
                "path": la.get("path"),
                "ver": la.get("apiVersion"),
                "products": sorted(api_products_live.get(la["id"], set())),
                "domain": None,
                "repo": None,
                "file": None,
                "policies": [],
                "flags": sorted(lflags),
                "side": sorted(set(lsends)),
                "sub": la.get("sub"),
                "targets": uniq_live,
                "srcs": ["live"],
                "diff": ["API presente nell'APIM ma non trovata nel codice"],
                "live": _live_summary(la),
            }
        )

    products: dict[str, dict[str, Any]] = {}
    for pid, p in code["products"].items():
        lp_ = prod_live.get(pid)
        np = {
            **p,
            "srcs": (["terraform"] if not p.get("external") else []) + (["live"] if lp_ else []),
            "diff": [],
        }
        if lp_:
            np["state"] = lp_.get("state")
            if not p.get("title") or p.get("external"):
                np["title"] = lp_.get("title")
            pub = str(p.get("published")).lower()
            if p.get("published") is not None and pub in ("true", "false"):
                if (pub == "true") != (lp_.get("state") == "published"):
                    np["diff"].append(
                        f"Pubblicato nel codice: {p['published']}, deployato: {lp_.get('state')}"
                    )
        elif has_live and not p.get("external"):
            np["diff"].append("Prodotto definito nel codice ma assente dall'APIM")
        products[pid] = np
    for pid, lp_ in prod_live.items():
        if pid not in products:
            products[pid] = {
                "title": lp_.get("title"),
                "domain": None,
                "repo": None,
                "file": None,
                "published": lp_.get("state") == "published",
                "sub": lp_.get("sub"),
                "state": lp_.get("state"),
                "srcs": ["live"],
                "diff": ["Prodotto presente nell'APIM ma non nel codice"],
            }
    for a in out_apis:
        for pid in a["products"]:
            products.setdefault(pid, {"title": pid, "srcs": [], "diff": [], "external": True})

    for a in out_apis:
        for t in a["targets"]:
            if "helm" in services[t["svc"]]["srcs"] and "helm" not in t["srcs"]:
                t["srcs"].append("helm")
    for coll in (
        list(services.values()),
        list(products.values()),
        out_apis,
        [t for a in out_apis for t in a["targets"]],
    ):
        for x in coll:
            x["srcs"] = sorted(set(x.get("srcs", [])), key=lambda s: _ORDER.get(s, 9))

    named_values = [
        {
            "name": n,
            "secret": bool(v and v["secret"]),
            "missing": v is None,
            "value": v.get("value") if v and not v["secret"] else None,
        }
        for n, v in sorted(live.used_nv.items())
    ]
    out_apis.sort(key=lambda a: (a["path"] or "", a["ver"] or ""))
    return {
        "apis": out_apis,
        "products": products,
        "services": services,
        "live": {
            "available": has_live,
            "apim": (apim or {}).get("apim"),
            "named_values": named_values,
            "backends": (apim or {}).get("backends") or [],
        }
        if has_live
        else {"available": False, "apim": None, "named_values": [], "backends": []},
    }
