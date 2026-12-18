"""Terraform of one repository → APIM products, APIs, policies and backends, per environment.

Ported from the ``apim-map`` tool (``tools/extract.py``), same rules, so its output can be
compared with the tool's (docs/ea-map/DESIGN-apim.md §5, §14). Differences: it works on the
files of one repository downloaded from GitHub, it reports the files that ``templatefile()``
asked for and were not downloaded (the collector fetches them and runs it again), and it
returns parse errors instead of printing them.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from typing import Any

from app.services.ea.apim.config import ENVS, INFRA_REPO
from app.services.ea.apim.hcl import FileSet, Rendered, is_unknown, to_str
from app.services.ea.apim.helm import helm_entries, is_values_file
from app.services.ea.apim.policy import analyse_policy, classify
from app.services.ea.apim.tfmodel import Block, Collection, EnvState, TfDir

_TFVARS_DIRS = ("weu-{env}", "itn-{env}", "{env}", "neu-{env}")
_DOMAINS = "src/domains/"


def s(v: Any) -> str | None:
    if v is None:
        return None
    if is_unknown(v):
        return str(v)
    return to_str(v)


def _src(b: Block) -> str:
    return re.sub(r"\?ref=.*$", "", str(b.body.get("source", "")).strip('"')).rstrip("/")


def is_api_module(b: Block) -> bool:
    return _src(b).endswith("api_management_api")


def is_product_module(b: Block) -> bool:
    return _src(b).endswith("api_management_product")


def stack_dirs(repo: str, paths: list[str]) -> list[str]:
    """Directories of the repository that are Terraform root modules with per-env tfvars:
    ``src/domains/<domain>`` in pagopa-infra, any directory with an ``env/`` folder elsewhere."""
    tf_dirs = {posixpath.dirname(p) for p in paths if p.endswith(".tf")}
    if repo == INFRA_REPO:
        return sorted(
            d
            for d in tf_dirs
            if d.startswith(_DOMAINS) and d.count("/") == len(_DOMAINS[:-1].split("/"))
        )
    env_dirs = {p.split("/env/", 1)[0] if "/env/" in p else "" for p in paths if "/env/" in p}
    env_dirs |= {"" for p in paths if p.startswith("env/")}
    return sorted(d for d in tf_dirs if d in env_dirs)


def wanted_paths(repo: str, paths: list[str]) -> list[str]:
    """Files to download on the first pass: Terraform of the stacks, their tfvars, Helm values."""
    stacks = set(stack_dirs(repo, paths))
    out = []
    for p in paths:
        d = posixpath.dirname(p)
        if p.endswith(".tf") and d in stacks:
            out.append(p)
        elif p.endswith("/terraform.tfvars") and "/env/" in f"/{p}":
            base = p.split("/env/", 1)[0] if "/env/" in p else ""
            if base in stacks:
                out.append(p)
        elif repo != INFRA_REPO and (
            is_values_file(p) or (p.endswith("/Chart.yaml") or p == "Chart.yaml")
        ):
            out.append(p)
    return out


def tfvars_for(stack: str, env: str, files: dict[str, str]) -> tuple[list[str], str | None]:
    for pat in _TFVARS_DIRS:
        envdir = pat.format(env=env)
        f = posixpath.join(stack, "env", envdir, "terraform.tfvars")
        if f in files:
            return [f], envdir
    return [], None


def _products(
    tfd: TfDir, st: EnvState, domain: str, repo: str, file_of: Any
) -> dict[str, dict[str, Any]]:
    products: dict[str, dict[str, Any]] = {}
    for (kind, typ, _name), b in tfd.blocks.items():
        if (kind == "module" and is_product_module(b)) or (
            kind == "resource" and typ == "azurerm_api_management_product"
        ):
            for _key, inst in Collection(st, b).instances():
                pid = s(inst.attr("product_id"))
                if not pid:
                    continue
                products.setdefault(
                    pid,
                    {
                        "id": pid,
                        "display_name": s(inst.attr("display_name")),
                        "description": s(inst.attr("description")),
                        "published": s(inst.attr("published")),
                        "subscription_required": s(inst.attr("subscription_required")),
                        "domain": domain,
                        "repo": repo,
                        "file": file_of(b.file),
                    },
                )
    return products


def _attached(tfd: TfDir, st: EnvState) -> tuple[Any, Any, Any, dict[str | None, str | None]]:
    """Policies, product links and backends declared as separate resources, by API name."""
    api_policy: dict[str, list[Any]] = defaultdict(list)
    op_policy: dict[str, list[tuple[str | None, Any]]] = defaultdict(list)
    product_api: dict[str, list[str | None]] = defaultdict(list)
    backends: dict[str | None, str | None] = {}
    for (_kind, typ, _name), b in tfd.blocks.items():
        if typ not in (
            "azurerm_api_management_api_policy",
            "azurerm_api_management_api_operation_policy",
            "azurerm_api_management_product_api",
            "azurerm_api_management_backend",
        ):
            continue
        for _key, inst in Collection(st, b).instances():
            if typ == "azurerm_api_management_backend":
                backends[s(inst.attr("name"))] = s(inst.attr("url"))
                continue
            an = s(inst.attr("api_name")) or ""
            if typ == "azurerm_api_management_api_policy":
                api_policy[an].append(inst.attr("xml_content"))
            elif typ == "azurerm_api_management_api_operation_policy":
                op_policy[an].append((s(inst.attr("operation_id")), inst.attr("xml_content")))
            else:
                product_api[an].append(s(inst.attr("product_id")))
    return api_policy, op_policy, product_api, backends


def _targets(
    policies: list[tuple[str, str | None, Any]],
    service_url: str | None,
    backends: dict[str | None, str | None],
    file_of: Any,
) -> tuple[list[dict[str, Any]], set[str], list[str], list[str]]:
    targets: list[dict[str, Any]] = []
    flags: set[str] = set()
    policy_files: list[str] = []
    sends: list[str] = []
    for scope, op, xml in policies:
        if isinstance(xml, Rendered):
            policy_files.append(file_of(xml.path))
        a = analyse_policy(xml)
        for u in a["base_urls"]:
            targets.append({"url": u, "source": "policy", "scope": scope, "operation": op})
        for bid in a["backend_ids"]:
            u = backends.get(bid)
            targets.append(
                {
                    "url": u or f"backend:{bid}",
                    "source": "backend-id",
                    "scope": scope,
                    "operation": op,
                }
            )
        for f in ("mock", "conditional", "rewrite", "dynamic"):
            if a[f]:
                flags.add(f)
        sends += a["send_requests"]
    if service_url:
        targets.insert(
            0, {"url": service_url, "source": "service_url", "scope": "api", "operation": None}
        )
    if not targets and "mock" in flags:
        targets.append({"url": None, "source": "mock", "scope": "api", "operation": None})
    seen: set[tuple[Any, ...]] = set()
    out: list[dict[str, Any]] = []
    for t in targets:
        k = (t["url"], t["scope"], t["operation"])
        if k in seen:
            continue
        seen.add(k)
        t.update(classify(t["url"]))
        if t["source"] == "mock":
            t["kind"] = "mock"
        out.append(t)
    if len({t["url"] for t in out}) > 1:
        flags.add("multi-backend")
    return out, flags, list(dict.fromkeys(policy_files)), sends


def _apis(
    tfd: TfDir, st: EnvState, env: str, domain: str, repo: str, envdir: str | None, file_of: Any
) -> list[dict[str, Any]]:
    api_policy, op_policy, product_api, backends = _attached(tfd, st)
    apis: list[dict[str, Any]] = []
    for (kind, typ, name), b in tfd.blocks.items():
        is_mod = kind == "module" and is_api_module(b)
        if not (is_mod or typ == "azurerm_api_management_api"):
            continue
        for key, inst in Collection(st, b).instances():
            api_name = s(inst.attr("name"))
            if s(inst.attr("path")) == "TODO":
                continue  # untouched microservice template
            if "api_version" in b.body:
                version = s(inst.attr("api_version"))
            elif "version" in b.body:
                version = s(inst.attr("version"))
            else:
                version = None
            pids: list[str | None] = []
            if "product_ids" in b.body:
                v = inst.attr("product_ids")
                if isinstance(v, list):
                    pids = [s(x) for x in v]
            pids += product_api.get(api_name or "", [])
            policies: list[tuple[str, str | None, Any]] = []
            if is_mod and "xml_content" in b.body:
                policies.append(("api", None, inst.attr("xml_content")))
            for x in api_policy.get(api_name or "", []):
                policies.append(("api", None, x))
            if is_mod and "api_operation_policies" in b.body:
                ops = inst.attr("api_operation_policies")
                if isinstance(ops, list):
                    for o in ops:
                        if isinstance(o, dict):
                            policies.append(
                                ("operation", s(o.get("operation_id")), o.get("xml_content"))
                            )
            for op, x in op_policy.get(api_name or "", []):
                policies.append(("operation", op, x))
            service_url = s(inst.attr("service_url")) if "service_url" in b.body else None
            if service_url in ("", "None"):
                service_url = None
            targets, flags, policy_files, sends = _targets(policies, service_url, backends, file_of)
            block = f"{'module' if is_mod else typ}.{name}" + (
                f"[{key!r}]" if key is not None else ""
            )
            apis.append(
                {
                    "id": f"{env}:{domain}:{name}:{key if key is not None else ''}",
                    "name": api_name,
                    "display_name": s(inst.attr("display_name")),
                    "path": s(inst.attr("path")),
                    "version": version,
                    "products": [p for p in pids if p],
                    "domain": domain,
                    "repo": repo,
                    "env_dir": envdir,
                    "tf_block": block,
                    "file": file_of(b.file),
                    "policy_files": policy_files,
                    "targets": targets,
                    "flags": sorted(flags),
                    "side_calls": sorted(set(sends)),
                    "subscription_required": s(inst.attr("subscription_required")),
                    # a data block only references an API defined elsewhere (it is used to
                    # attach policies to it): folded into that API by the model
                    "data_ref": kind == "data",
                }
            )
    return apis


def extract_repo(repo: str, files: FileSet) -> dict[str, Any]:
    """Products and APIs per environment, Helm ingress entries per environment, errors."""
    paths = list(files.files)

    def file_of(path: str) -> str:
        return f"{repo}/{path}"

    out: dict[str, Any] = {
        "envs": {env: {"products": {}, "apis": []} for env in ENVS},
        "helm": {env: [] for env in ENVS},
        "errors": {},
    }
    for stack in stack_dirs(repo, paths):
        tfd = TfDir(stack, files)
        out["errors"].update(tfd.errors)
        if "api_management" not in tfd.text():
            continue
        domain = posixpath.basename(stack) if repo == INFRA_REPO else repo
        for env in ENVS:
            tfvars, envdir = tfvars_for(stack, env, files.files)
            if not tfvars:
                continue
            st = tfd.env(tfvars)
            env_out = out["envs"][env]
            for pid, p in _products(tfd, st, domain, repo, file_of).items():
                env_out["products"].setdefault(pid, p)
            env_out["apis"] += _apis(tfd, st, env, domain, repo, envdir, file_of)
        out["errors"].update(tfd.errors)
    if repo != INFRA_REPO:
        for env in ENVS:
            out["helm"][env] = helm_entries(repo, files.files, env)
    return out
