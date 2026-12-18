"""APIM policy analysis and backend classification, shared by the code and the live side.

Ported from the ``apim-map`` tool (``analyse_policy``, ``classify`` and ``clean_expr_url`` in
``tools/extract.py``). Addition: masked addresses (``ip-<hash>``, see :mod:`.mask`) are
classified as IP backends (docs/ea-map/DESIGN-apim.md §5, §9).
"""

from __future__ import annotations

import re
from typing import Any

from app.services.ea.apim.hcl import is_unknown

URL_RE = re.compile(r"https?://[^\s\"'<>()]+")
MASKED_IP_RE = re.compile(r"^ip-[0-9a-f]{8}$")


def clean_expr_url(raw: str) -> tuple[str, bool]:
    """``base-url`` may be a policy expression: ``@("https://host"+context.Variables["x"])``.
    Keep the string literals that build the URL; the bool says it was an expression."""
    raw = raw.strip()
    if not raw.startswith("@"):
        return raw, False
    lits = re.findall(r'"((?:[^"\\]|\\.)*)"', raw)
    lits = [
        x for x in lits if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_\-]*", x) or x.startswith("http")
    ]
    m = URL_RE.search("".join(lits))
    return (m.group(0) if m else raw), True


def analyse_policy(xml: Any) -> dict[str, Any]:
    """Backends, flags and side calls of one policy document."""
    res: dict[str, Any] = {
        "base_urls": [],
        "backend_ids": [],
        "mock": False,
        "conditional": False,
        "send_requests": [],
        "rewrite": False,
        "dynamic": False,
    }
    if not xml or is_unknown(xml):
        return res
    text = str(xml)
    for m in re.finditer(r"<set-backend-service\b([^>]*)/?>", text, re.S):
        attrs = m.group(1)
        bu = re.search(r'base-url\s*=\s*"(.*)"', attrs, re.S)
        if bu:
            raw = bu.group(1)
            url, dyn = clean_expr_url(raw)
            if dyn:
                res["dynamic"] = True
            if raw.strip().startswith("@") and not url.startswith("http"):
                # backend chosen from a variable: look for URLs in set-variable
                for vm in re.finditer(r'<set-variable[^>]*value="([^"]*https?://[^"]*)"', text):
                    u = URL_RE.search(vm.group(1))
                    if u:
                        res["base_urls"].append(u.group(0))
                res["dynamic"] = True
                continue
            res["base_urls"].append(url)
        bid = re.search(r'backend-id\s*=\s*"([^"]*)"', attrs)
        if bid:
            res["backend_ids"].append(bid.group(1))
    if re.search(r"<(choose|when)\b", text) and "set-backend-service" in text:
        res["conditional"] = True
    if re.search(r"<(mock-response|return-response)\b", text):
        res["mock"] = True
    if "<rewrite-uri" in text:
        res["rewrite"] = True
    for m in re.finditer(r"<send-request\b.*?</send-request>", text, re.S):
        u = re.search(r"<set-url>\s*(.*?)\s*</set-url>", m.group(0), re.S)
        if u:
            uu = URL_RE.search(u.group(1))
            if uu:
                res["send_requests"].append(uu.group(0).rstrip('";)'))
    res["base_urls"] = list(dict.fromkeys(u.rstrip('/";)') for u in res["base_urls"]))
    return res


_AZ = re.compile(r"\{\{az:(.+):([^:}]+)\}\}")
_NV = re.compile(r"(?:https?://)?\{\{([^}]+)\}\}(.*)")
_HOST = re.compile(r"https?://([^/:?#]+)(?::[^/]*)?(/.*)?")
_AKS_DOMAIN = re.compile(r"^(?:weu|itn)[a-z]*\.([a-z0-9\-]+)\.internal")


def classify(url: str | None) -> dict[str, Any]:
    """Backend kind (aks, appservice, function, storage, ip, external...) and service guess."""
    az = _AZ.search(url or "")
    if az and url is not None:
        rtype, rname = az.group(1), az.group(2)
        low = rtype.lower()
        if "function" in low:
            kind = "function"
        elif "app_service" in low or "web_app" in low:
            kind = "appservice"
        elif "storage" in low or "cdn" in low or "frontdoor" in low:
            kind = "storage"
        elif "container_app" in low:
            kind = "containerapp"
        else:
            kind = "azure"
        return {
            "kind": kind,
            "host": None,
            "service": rname,
            "resource_type": rtype,
            "path": url.split("}}", 1)[-1] or "/",
        }
    nv = _NV.match(url or "")
    if nv:
        return {
            "kind": "named-value",
            "host": None,
            "service": nv.group(1),
            "named_value": nv.group(1),
            "path": nv.group(2) or "/",
        }
    if not url or not url.startswith("http"):
        return {"kind": "unknown", "host": None, "service": None, "path": None}
    m = _HOST.match(url)
    if not m:
        return {"kind": "unknown", "host": None, "service": None, "path": url}
    host = m.group(1).lower()
    path = m.group(2) or "/"
    seg = [p for p in path.split("/") if p]
    first = seg[0] if seg else None
    if "${" in host or "<unknown" in host:
        return {"kind": "unknown", "host": host, "service": first, "path": path}
    if MASKED_IP_RE.match(host):
        return {"kind": "ip", "host": host, "service": first, "path": path}
    if host.endswith(".azurewebsites.net"):
        name = host.split(".")[0]
        kind = "function" if re.search(r"(fn|func|function)", name) else "appservice"
        return {"kind": kind, "host": host, "service": name, "path": path}
    if host.endswith(".azurecontainerapps.io"):
        return {"kind": "containerapp", "host": host, "service": host.split(".")[0], "path": path}
    if host.endswith(".azure-api.net") or (
        host.startswith("api.") and "platform.pagopa.it" in host
    ):
        return {"kind": "apim", "host": host, "service": first, "path": path}
    if host.endswith((".blob.core.windows.net", ".web.core.windows.net")):
        return {"kind": "storage", "host": host, "service": host.split(".")[0], "path": path}
    if ".internal." in host or host.endswith(".svc.cluster.local") or re.match(r"^(weu|itn)", host):
        # AKS ingress: <location><env>.<domain>.internal.<env>.platform.pagopa.it/<service>
        dom = _AKS_DOMAIN.match(host)
        return {
            "kind": "aks",
            "host": host,
            "service": first,
            "path": path,
            "aks_domain": dom.group(1) if dom else None,
            "ingress_host": host,
        }
    if re.match(r"^\d+\.\d+\.\d+\.\d+$", host) or host.startswith("10."):
        return {"kind": "ip", "host": host, "service": first, "path": path}
    return {"kind": "external", "host": host, "service": first, "path": path}


def seg1(path: str | None) -> str:
    """First segment of a path, ignoring a regex tail (``/svc/(.*)`` → ``svc``)."""
    p = re.sub(r"\(.*$", "", path or "")
    s = [x for x in p.split("/") if x]
    return s[0] if s else ""
