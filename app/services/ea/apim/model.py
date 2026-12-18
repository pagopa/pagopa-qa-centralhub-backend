"""Extracts of all repositories → the code model of one environment (APIs, products, services).

Ported from the ``apim-map`` tool: the Helm attachment of ``tools/extract.py`` (done here,
after all repositories are read, because pagopa-infra APIs point at microservice ingresses)
and ``tools/build_data.py``.
"""

from __future__ import annotations

from typing import Any

from app.services.ea.apim.config import INFRA_REPO
from app.services.ea.apim.helm import helm_index

_HELM_KEYS = (
    "repo",
    "chart",
    "chart_key",
    "namespace",
    "image",
    "tag",
    "path",
    "values_file",
    "fullname",
)


def _attach_helm(apis: list[dict[str, Any]], entries: list[dict[str, Any]]) -> None:
    idx = helm_index(entries)
    for a in apis:
        for t in a["targets"]:
            if t["kind"] == "aks" and t.get("host"):
                hits = idx.get((t["host"], t.get("service") or ""), [])
                if hits:
                    # prefer non-canary chart keys
                    h = sorted(
                        hits,
                        key=lambda e: (
                            "canary" in str(e["chart_key"]) or "blue" in str(e["chart_key"])
                        ),
                    )[0]
                    t["helm"] = {k: h.get(k) for k in _HELM_KEYS}
                    t["helm_variants"] = len(hits)


def service_of(t: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    k = t["kind"]
    h = t.get("helm")
    if k == "aks":
        if h:
            sid = f"aks:{h['repo']}:{h.get('chart_key') or ''}:{t['host']}:{t.get('service')}"
            return sid, {
                "kind": "aks",
                "label": t.get("service") or h["repo"],
                "host": t["host"],
                "cluster": t.get("aks_domain"),
                "repo": h["repo"],
                "chart": h.get("chart"),
                "ns": h.get("namespace"),
                "image": h.get("image"),
                "tag": h.get("tag"),
                "values": h.get("values_file"),
                "ingress": h.get("path"),
                "verified": True,
            }
        sid = f"aks:{t['host']}:{t.get('service')}"
        return sid, {
            "kind": "aks",
            "label": t.get("service") or t["host"],
            "host": t["host"],
            "cluster": t.get("aks_domain"),
            "verified": False,
        }
    if k in ("appservice", "function", "storage", "containerapp", "azure"):
        name = t.get("service") or t.get("host")
        return f"{k}:{name}", {
            "kind": k,
            "label": name,
            "host": t.get("host"),
            "rtype": t.get("resource_type"),
        }
    if k == "named-value":
        return f"nv:{t['named_value']}", {"kind": k, "label": "{{" + t["named_value"] + "}}"}
    if k == "mock":
        return "mock", {"kind": "mock", "label": "Risposta mock (policy)"}
    host = t.get("host") or (t.get("url") or "?")
    return f"{k}:{host}", {"kind": k, "label": host, "host": t.get("host")}


def _fold_data_refs(apis: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A ``data "azurerm_api_management_api"`` block is not an API definition: the stack that
    declares it only attaches policies to an API defined elsewhere. Its targets, policies,
    flags and side calls go to the API with the same name; it is kept as an API of its own
    only when no stack read defines that API. (The apim-map tool counted it as a second
    definition, which produced "defined twice" and "only in the deployed product" notes.)"""
    defined: dict[str, list[dict[str, Any]]] = {}
    for a in apis:
        if not a.get("data_ref"):
            # a versioned API is stored in APIM as "<name>-<version>": data blocks use either
            for key in {a["name"], f"{a['name']}-{a['version']}" if a["version"] else a["name"]}:
                defined.setdefault(key, []).append(a)
    out = []
    for a in apis:
        # versions of one API share its name: an ambiguous reference is left as it is
        cands = defined.get(a["name"], []) if a.get("data_ref") else []
        owner = cands[0] if len(cands) == 1 else None
        if owner is None:
            out.append(a)
            continue
        known = {(t["url"], t["scope"], t["operation"]) for t in owner["targets"]}
        for t in a["targets"]:
            if (t["url"], t["scope"], t["operation"]) not in known:
                owner["targets"].append({**t, "contributed_by": a["file"]})
        owner["policy_files"] = list(dict.fromkeys(owner["policy_files"] + a["policy_files"]))
        owner["flags"] = sorted(set(owner["flags"]) | set(a["flags"]))
        owner["side_calls"] = sorted(set(owner["side_calls"]) | set(a["side_calls"]))
        owner.setdefault("contributors", []).append(a["file"])
    for a in out:
        if len({t["url"] for t in a["targets"]}) > 1 and "multi-backend" not in a["flags"]:
            a["flags"] = sorted({*a["flags"], "multi-backend"})
    return out


def build_env(extracts: dict[str, dict[str, Any]], env: str) -> dict[str, Any]:
    """Code model of one environment from the per-repository extracts."""
    raw_apis: list[dict[str, Any]] = []
    raw_products: dict[str, dict[str, Any]] = {}
    entries: list[dict[str, Any]] = []
    # pagopa-infra first, as in the tool: its product definitions win
    for repo in sorted(extracts, key=lambda r: (r != INFRA_REPO, r)):
        e = extracts[repo]
        env_e = (e.get("envs") or {}).get(env) or {}
        raw_apis += env_e.get("apis", [])
        for pid, p in (env_e.get("products") or {}).items():
            raw_products.setdefault(pid, p)
        entries += (e.get("helm") or {}).get(env, [])
    raw_apis = _fold_data_refs(raw_apis)
    _attach_helm(raw_apis, entries)

    services: dict[str, dict[str, Any]] = {}
    apis: list[dict[str, Any]] = []
    for a in raw_apis:
        ts = []
        for t in a["targets"]:
            sid, sv = service_of(t)
            services.setdefault(sid, sv)
            ts.append(
                {
                    "url": t.get("url"),
                    "kind": t["kind"],
                    "src": t["source"],
                    "scope": t["scope"],
                    "op": t.get("operation"),
                    "svc": sid,
                    "via": t.get("contributed_by"),
                }
            )
        apis.append(
            {
                "id": a["id"],
                "name": a["name"],
                "title": a["display_name"],
                "path": a["path"],
                "ver": a["version"],
                "products": sorted(set(a["products"])),
                "domain": a["domain"],
                "repo": a["repo"],
                "file": a["file"],
                "policies": a["policy_files"],
                "flags": a["flags"],
                "side": a["side_calls"],
                "sub": a["subscription_required"],
                "targets": ts,
                "contributors": a.get("contributors", []),
                "data_ref": bool(a.get("data_ref")),
            }
        )
    products: dict[str, dict[str, Any]] = {}
    for pid, p in raw_products.items():
        products[pid] = {
            "title": p["display_name"],
            "domain": p["domain"],
            "repo": p["repo"],
            "file": p["file"],
            "published": p["published"],
            "sub": p["subscription_required"],
        }
    for a in apis:
        for pid in a["products"]:
            if pid not in products:
                products[pid] = {
                    "title": pid,
                    "domain": None,
                    "repo": None,
                    "file": None,
                    "published": None,
                    "sub": None,
                    "external": True,
                }
    apis.sort(key=lambda a: (a["path"] or "", a["ver"] or ""))
    return {"apis": apis, "products": products, "services": services}
