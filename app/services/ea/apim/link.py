"""APIM map ↔ EA Map: components and areas, computed at read time and never written to the map
(docs/ea-map/DESIGN-apim.md §6).

- A service is a component when the Helm values that verified its ingress belong to the
  component's repository (the component id is the repository name).
- An API belongs to the components of the services it calls and to the component whose
  repository defines it (``infra/`` of the microservice).
- Its area is the area of the product of its first component; an API with no component takes
  the area most of the linked APIs of the same pagopa-infra folder have. No alias table.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from app.services.ea.apim.config import INFRA_REPO


@dataclass(frozen=True)
class MapNode:
    id: str
    kind: str
    name: str
    parent_id: str | None


def _area_of(node_id: str, nodes: dict[str, MapNode]) -> MapNode | None:
    seen: set[str] = set()
    cur = nodes.get(node_id)
    while cur is not None and cur.id not in seen:
        if cur.kind == "area":
            return cur
        seen.add(cur.id)
        cur = nodes.get(cur.parent_id) if cur.parent_id else None
    return None


def _product_of(node_id: str, nodes: dict[str, MapNode]) -> MapNode | None:
    cur = nodes.get(node_id)
    parent = nodes.get(cur.parent_id) if cur and cur.parent_id else None
    return parent if parent is not None and parent.kind == "product" else None


def annotate(view: dict[str, Any], nodes: dict[str, MapNode]) -> None:
    """Add ``node_id`` to services and ``components``, ``area``, ``product``, ``folder`` to APIs."""
    components = {i for i, n in nodes.items() if n.kind == "component"}
    for s in view["services"].values():
        repo = s.get("repo")
        s["node_id"] = repo if repo in components and s.get("verified") else None

    by_folder: dict[str, Counter[str]] = {}
    for a in view["apis"]:
        comps: list[str] = []
        if a.get("repo") in components:
            comps.append(a["repo"])
        for t in a["targets"]:
            nid = view["services"][t["svc"]].get("node_id")
            if nid and nid not in comps:
                comps.append(nid)
        a["components"] = comps
        a["folder"] = a.get("domain")
        area = _area_of(comps[0], nodes) if comps else None
        product = _product_of(comps[0], nodes) if comps else None
        a["area"] = {"id": area.id, "name": area.name} if area else None
        a["area_source"] = "component" if area else None
        a["product"] = {"id": product.id, "name": product.name} if product else None
        if area and a.get("repo") == INFRA_REPO and a.get("folder"):
            by_folder.setdefault(a["folder"], Counter())[area.id] += 1

    for a in view["apis"]:
        if a["area"] is None and a.get("repo") == INFRA_REPO and a.get("folder") in by_folder:
            folder_area = by_folder[a["folder"]].most_common(1)[0][0]
            a["area"] = {"id": folder_area, "name": nodes[folder_area].name}
            a["area_source"] = "folder"

    for pid, p in view["products"].items():
        areas: Counter[str] = Counter(
            a["area"]["id"] for a in view["apis"] if pid in a["products"] and a["area"]
        )
        area_id: str | None = areas.most_common(1)[0][0] if areas else None
        p["area"] = {"id": area_id, "name": nodes[area_id].name} if area_id else None
