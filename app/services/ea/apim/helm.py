"""Ingress host/path → microservice, from ``helm/values-<env>.yaml``.

Ported from the ``apim-map`` tool (``tools/helm_index.py``), on downloaded files.
"""

from __future__ import annotations

import posixpath
import re
from typing import Any

import yaml

from app.services.ea.apim.policy import seg1

_VALUES = re.compile(r"(^|/)[^/]*values-(dev|uat|prod)\.yaml$")


def is_values_file(path: str) -> bool:
    return bool(_VALUES.search(path))


def _walk(node: Any, chart_key: str | None, out: list[dict[str, Any]], ctx: dict[str, Any]) -> None:
    if isinstance(node, dict):
        ing = node.get("ingress")
        if (
            isinstance(ing, dict)
            and ing.get("host")
            and ing.get("path")
            and ing.get("create", True) is not False
        ):
            image = node.get("image")
            img: dict[str, Any] = image if isinstance(image, dict) else {}
            out.append(
                {
                    "chart_key": chart_key,
                    "host": str(ing["host"]).lower(),
                    "path": str(ing["path"]),
                    "port": ing.get("servicePort"),
                    "image": img.get("repository"),
                    "tag": str(img.get("tag")) if img.get("tag") is not None else None,
                    "namespace": node.get("namespace") or ctx.get("namespace"),
                    "fullname": node.get("fullnameOverride") or None,
                }
            )
        ns = node.get("namespace") or ctx.get("namespace")
        for k, v in node.items():
            if k == "ingress":
                continue
            _walk(v, chart_key if chart_key else str(k), out, {**ctx, "namespace": ns})
    elif isinstance(node, list):
        for x in node:
            _walk(x, chart_key, out, ctx)


def helm_entries(repo: str, files: dict[str, str], env: str) -> list[dict[str, Any]]:
    """Ingress entries of every ``*values-<env>.yaml`` of a repository."""
    out: list[dict[str, Any]] = []
    for path in sorted(files):
        m = _VALUES.search(path)
        if not m or m.group(2) != env:
            continue
        try:
            data = yaml.safe_load(files[path])
        except yaml.YAMLError:
            continue
        chart = None
        chart_file = posixpath.join(posixpath.dirname(path), "Chart.yaml")
        if chart_file in files:
            try:
                chart = (yaml.safe_load(files[chart_file]) or {}).get("name")
            except (yaml.YAMLError, AttributeError):
                chart = None
        found: list[dict[str, Any]] = []
        _walk(data, None, found, {})
        for e in found:
            e["repo"] = repo
            e["chart"] = chart
            e["values_file"] = f"{repo}/{path}"
            e["key"] = [e["host"], seg1(e["path"])]
            out.append(e)
    return out


def helm_index(entries: list[dict[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    idx: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for e in entries:
        idx.setdefault((e["key"][0], e["key"][1]), []).append(e)
    return idx
