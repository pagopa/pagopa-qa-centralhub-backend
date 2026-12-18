"""APIM map of the EA Map (docs/ea-map/DESIGN-apim.md)."""

from __future__ import annotations

# ruff: noqa: S101
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.deps import get_db
from app.main import app
from app.models.ea_apim import EaApimModel, EaApimRepoSnapshot, EaApimRun
from app.models.feature_visibility import FeatureVisibility
from app.services.ea.apim import live as live_svc
from app.services.ea.apim.collect import run_code
from app.services.ea.apim.extract import extract_repo, stack_dirs, wanted_paths
from app.services.ea.apim.hcl import FileSet, Unknown
from app.services.ea.apim.link import MapNode, annotate
from app.services.ea.apim.mask import GUID_MASK, ip_token, mask_data, mask_text
from app.services.ea.apim.merge import merge_env
from app.services.ea.apim.model import build_env
from app.services.ea.apim.policy import analyse_policy, classify
from app.services.ea.apim.runs import ApimRunBusyError, create_run
from app.services.ea.apim.tfmodel import Collection, TfDir
from app.services.ea.sync.sources import RepoInfo, RepoTree, SourceError
from tests._db import TestSession, get_test_db
from tests.test_ea_service import _wipe

NOW = datetime.now(UTC)
INFRA = "pagopa-infra"
GPD = "pagopa-gpd-payments"
HOST = "weuprod.gps.internal.platform.pagopa.it"

# ---- fixtures: a small pagopa-infra and one microservice --------------------------------

INFRA_FILES = {
    "src/domains/gps-app/main.tf": """
locals {
  project = "${var.prefix}-${var.env_short}"
  gps_host = "https://${var.location_short}${var.env}.gps.internal.platform.pagopa.it"
}
variable "prefix" { default = "pagopa" }
variable "location_short" { default = "weu" }
module "apim_gpd_payments_product" {
  source       = "./.terraform/modules/__v3__/api_management_product"
  product_id   = "gpd-payments"
  display_name = "GPD Payments"
  published    = true
  subscription_required = true
}
module "apim_gpd_payments_api_v1" {
  source       = "./.terraform/modules/__v3__/api_management_api"
  name         = "${var.env_short}-gpd-payments-api"
  display_name = "GPD Payments"
  path         = "gpd/payments"
  api_version  = "v1"
  product_ids  = [module.apim_gpd_payments_product.product_id]
  service_url  = "${local.gps_host}/pagopa-gpd-payments"
  xml_content  = templatefile("./api/payments/v1/_base_policy.xml.tpl", {
    hostname = local.gps_host
  })
  api_operation_policies = [{
    operation_id = "getReceipt"
    xml_content  = file("./api/payments/v1/get_receipt.xml")
  }]
}
module "apim_gpd_mock_api" {
  source      = "./.terraform/modules/__v3__/api_management_api"
  count       = var.env_short == "d" ? 1 : 0
  name        = "${var.env_short}-gpd-mock-api"
  path        = "gpd/mock"
  xml_content = "<policies><inbound><return-response/></inbound></policies>"
}
""",
    "src/domains/gps-app/env/weu-prod/terraform.tfvars": 'env_short = "p"\nenv = "prod"\n',
    "src/domains/gps-app/env/weu-dev/terraform.tfvars": 'env_short = "d"\nenv = "dev"\n',
    "src/domains/gps-app/api/payments/v1/_base_policy.xml.tpl": (
        "<policies><inbound><base/>"
        '<set-backend-service base-url="${hostname}/pagopa-gpd-payments" />'
        "</inbound></policies>"
    ),
    "src/domains/gps-app/api/payments/v1/get_receipt.xml": (
        '<policies><inbound><set-backend-service base-url="http://10.1.2.3/legacy" />'
        "</inbound></policies>"
    ),
    # a data block that only attaches a policy to an API defined in gps-app
    "src/domains/fdr-app/main.tf": """
data "azurerm_api_management_api" "gpd_payments" {
  name                = "${var.env_short}-gpd-payments-api"
  api_management_name = "apim"
  resource_group_name = "rg"
  revision            = "1"
}
resource "azurerm_api_management_api_operation_policy" "fdr_op" {
  api_name            = data.azurerm_api_management_api.gpd_payments.name
  api_management_name = "apim"
  resource_group_name = "rg"
  operation_id        = "fdrOp"
  xml_content = <<XML
<policies><inbound><set-backend-service
  base-url="https://weuprod.fdr.internal.platform.pagopa.it/pagopa-fdr" /></inbound></policies>
XML
}
""",
    "src/domains/fdr-app/env/weu-prod/terraform.tfvars": 'env_short = "p"\n',
    "src/domains/other-app/main.tf": 'resource "azurerm_resource_group" "rg" { name = "x" }\n',
    "src/domains/other-app/env/weu-prod/terraform.tfvars": 'env_short = "p"\n',
    "README.md": "not read",
}

GPD_FILES = {
    "infra/04_apim_api.tf": """
module "apim_gpd_payments_helpdesk" {
  source       = "git::https://github.com/pagopa/terraform-azurerm-v3.git//api_management_api?ref=v8"
  name         = "${var.env_short}-gpd-payments-helpdesk"
  path         = "gpd-payments-helpdesk"
  api_version  = "v1"
  product_ids  = ["gpd-payments-helpdesk"]
  service_url  = "https://weuprod.gps.internal.platform.pagopa.it/pagopa-gpd-payments"
}
""",
    "infra/env/weu-prod/terraform.tfvars": 'env_short = "p"\n',
    "helm/values-prod.yaml": """
microservice-chart:
  namespace: gps
  image:
    repository: ghcr.io/pagopa/pagopa-gpd-payments
    tag: 1.2.3
  ingress:
    create: true
    host: weuprod.gps.internal.platform.pagopa.it
    path: /pagopa-gpd-payments/(.*)
""",
    "helm/values-dev.yaml": """
microservice-chart:
  ingress:
    host: weudev.gps.internal.platform.pagopa.it
    path: /pagopa-gpd-payments/(.*)
""",
    "helm/Chart.yaml": "name: pagopa-gpd-payments\n",
}


def _extracts() -> dict[str, dict[str, Any]]:
    out = {}
    for repo, files in ((INFRA, INFRA_FILES), (GPD, GPD_FILES)):
        fs = FileSet({p: files[p] for p in wanted_paths(repo, list(files))})
        ex = extract_repo(repo, fs)
        extra = {p: files[p] for p in fs.missing if p in files}
        if extra:
            ex = extract_repo(repo, FileSet({**fs.files, **extra}))
        out[repo] = ex
    return out


# ---- evaluator ----------------------------------------------------------------------------


def test_templatefile_reads_from_the_file_set_and_records_missing_files() -> None:
    files = {
        "s/main.tf": """
resource "azurerm_api_management_api_policy" "p" {
  api_name    = "x"
  xml_content = templatefile("${path.module}/a/p.xml", { host = "h" })
}
resource "azurerm_api_management_api_policy" "q" {
  api_name    = "y"
  xml_content = templatefile("./a/missing.xml", {})
}
""",
        "s/a/p.xml": "<x>${host}</x>",
    }
    fs = FileSet(files)
    tfd = TfDir("s", fs)
    st = tfd.env([])
    p = Collection(st, tfd.blocks[("resource", "azurerm_api_management_api_policy", "p")])
    q = Collection(st, tfd.blocks[("resource", "azurerm_api_management_api_policy", "q")])
    rendered = p.instances()[0][1].attr("xml_content")
    assert rendered == "<x>h</x>"
    assert rendered.path == "s/a/p.xml"
    assert isinstance(q.instances()[0][1].attr("xml_content"), Unknown)
    assert fs.missing == {"s/a/missing.xml"}


def test_stack_dirs_and_wanted_paths() -> None:
    assert stack_dirs(INFRA, list(INFRA_FILES)) == [
        "src/domains/fdr-app",
        "src/domains/gps-app",
        "src/domains/other-app",
    ]
    wanted = wanted_paths(INFRA, list(INFRA_FILES))
    assert "README.md" not in wanted
    assert "src/domains/gps-app/api/payments/v1/get_receipt.xml" not in wanted  # second pass
    assert set(wanted_paths(GPD, list(GPD_FILES))) == set(GPD_FILES)


# ---- extraction ----------------------------------------------------------------------------


def test_extract_apis_products_policies_and_env_gating() -> None:
    ex = _extracts()[INFRA]
    prod = {a["name"]: a for a in ex["envs"]["prod"]["apis"]}
    dev = {a["name"]: a for a in ex["envs"]["dev"]["apis"]}
    assert "p-gpd-mock-api" not in prod and "d-gpd-mock-api" in dev  # count = env_short == "d"
    api = prod["p-gpd-payments-api"]
    assert api["path"] == "gpd/payments" and api["version"] == "v1"
    assert api["products"] == ["gpd-payments"]
    urls = {(t["url"], t["scope"], t["operation"]) for t in api["targets"]}
    assert (
        "https://weuprod.gps.internal.platform.pagopa.it/pagopa-gpd-payments",
        "api",
        None,
    ) in urls
    assert ("http://10.1.2.3/legacy", "operation", "getReceipt") in urls
    assert api["policy_files"] == [
        "pagopa-infra/src/domains/gps-app/api/payments/v1/_base_policy.xml.tpl",
        "pagopa-infra/src/domains/gps-app/api/payments/v1/get_receipt.xml",
    ]
    assert "multi-backend" in api["flags"]
    assert ex["envs"]["prod"]["products"]["gpd-payments"]["published"] == "true"
    assert dev["d-gpd-mock-api"]["targets"][0]["kind"] == "mock"
    fdr = [a for a in ex["envs"]["prod"]["apis"] if a["domain"] == "fdr-app"]
    assert fdr and fdr[0]["data_ref"] is True


def test_helm_entries_of_a_microservice() -> None:
    helm = _extracts()[GPD]["helm"]["prod"]
    assert helm[0]["key"] == [HOST, "pagopa-gpd-payments"]
    assert helm[0]["chart"] == "pagopa-gpd-payments" and helm[0]["tag"] == "1.2.3"
    assert _extracts()[GPD]["helm"]["uat"] == []


# ---- policies and backends ----------------------------------------------------------------


def test_analyse_policy_expressions_variables_and_flags() -> None:
    xml = """<policies><inbound>
      <set-variable name="be" value="https://b.example.com/x" />
      <choose><when condition="@(true)">
        <set-backend-service
          base-url="@(&quot;x&quot; + (string)context.Variables[&quot;be&quot;])" />
      </when></choose>
      <set-backend-service backend-id="my-backend" />
      <rewrite-uri template="/y" />
      <send-request mode="new"><set-url>https://side.example.com/token</set-url></send-request>
      <return-response />
    </inbound></policies>"""
    r = analyse_policy(xml)
    assert r["base_urls"] == ["https://b.example.com/x"]
    assert r["backend_ids"] == ["my-backend"]
    assert r["conditional"] and r["dynamic"] and r["rewrite"] and r["mock"]
    assert r["send_requests"] == ["https://side.example.com/token"]
    assert analyse_policy(Unknown("x"))["base_urls"] == []


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        (f"https://{HOST}/svc", "aks"),
        ("https://pagopa-p-fn-x.azurewebsites.net", "function"),
        ("https://pagopa-p-app-x.azurewebsites.net", "appservice"),
        ("https://acc.blob.core.windows.net", "storage"),
        ("https://api.platform.pagopa.it/x", "apim"),
        ("https://{{az:module:function_app:fn}}", "function"),
        ("{{default-nodo-backend}}/x", "named-value"),
        ("http://10.1.2.3/x", "ip"),
        ("https://ip-0123abcd/x", "ip"),
        ("https://github.com", "external"),
        (None, "unknown"),
    ],
)
def test_classify(url: str | None, kind: str) -> None:
    assert classify(url)["kind"] == kind


# ---- model ----------------------------------------------------------------------------------


def test_data_reference_is_folded_into_the_api_it_points_to() -> None:
    model = build_env(_extracts(), "prod")
    names = [a["name"] for a in model["apis"]]
    assert names.count("p-gpd-payments-api") == 1
    api = next(a for a in model["apis"] if a["name"] == "p-gpd-payments-api")
    fdr = [t for t in api["targets"] if t["op"] == "fdrOp"]
    assert fdr and fdr[0]["via"] == "pagopa-infra/src/domains/fdr-app/main.tf"
    assert api["contributors"] == ["pagopa-infra/src/domains/fdr-app/main.tf"]


def test_versioned_name_reference_is_folded_too() -> None:
    def api(name: str, ver: str | None, ref: bool) -> dict[str, Any]:
        return {
            "id": name,
            "name": name,
            "display_name": None,
            "path": "p",
            "version": ver,
            "products": [],
            "domain": "d",
            "repo": INFRA,
            "file": f"f-{ref}",
            "policy_files": [],
            "targets": [],
            "flags": [],
            "side_calls": [],
            "subscription_required": None,
            "data_ref": ref,
        }

    ex = {
        INFRA: {
            "envs": {"prod": {"apis": [api("x-api", "v2", False), api("x-api-v2", None, True)]}}
        }
    }
    assert [a["name"] for a in build_env(ex, "prod")["apis"]] == ["x-api"]


def test_aks_backend_is_verified_on_helm() -> None:
    model = build_env(_extracts(), "prod")
    api = next(a for a in model["apis"] if a["name"] == "p-gpd-payments-api")
    svc = model["services"][next(t["svc"] for t in api["targets"] if t["kind"] == "aks")]
    assert svc["verified"] and svc["repo"] == GPD and svc["tag"] == "1.2.3"


# ---- merge with the live APIM ----------------------------------------------------------------


def _live_dump() -> dict[str, Any]:
    return {
        "apim": "pagopa-p-apim",
        "named_values": [
            {
                "name": "nodo",
                "displayName": "nodo",
                "secret": False,
                "value": "https://ip-0123abcd",
            },
            {"name": "key", "displayName": "key", "secret": True, "value": None},
        ],
        "backends": [],
        "apis": [
            {
                "id": "p-gpd-payments-api-v1",
                "name": "GPD Payments",
                "path": "gpd/payments",
                "apiVersion": "v1",
                "revision": "1",
                "serviceUrl": "https://dead.example.com",
                "sub": True,
                "policy": (
                    '<policies><inbound><set-backend-service base-url="'
                    f'https://{HOST}/pagopa-gpd-payments" /></inbound></policies>'
                ),
                "operations": [
                    {"id": "op", "policy": '<set-backend-service base-url="{{nodo}}/ws" />'}
                ],
            },
            {
                "id": "only-live",
                "name": "Only live",
                "path": "only",
                "apiVersion": None,
                "revision": "1",
                "serviceUrl": "http://localhost:8080",
                "sub": False,
                "policy": None,
                "operations": [],
            },
        ],
        "products": [
            {
                "id": "gpd-payments",
                "title": "GPD",
                "state": "notPublished",
                "apis": ["p-gpd-payments-api-v1"],
            },
            {
                "id": "extra",
                "title": "Extra",
                "state": "published",
                "apis": ["p-gpd-payments-api-v1"],
            },
        ],
    }


def test_merge_without_live_has_no_differences() -> None:
    view = merge_env("prod", build_env(_extracts(), "prod"), None)
    assert view["live"]["available"] is False
    assert all(not a["diff"] for a in view["apis"])
    assert all(a["srcs"] == ["terraform"] for a in view["apis"])


def test_merge_with_live_sources_and_differences() -> None:
    view = merge_env("prod", build_env(_extracts(), "prod"), _live_dump())
    by_name = {a["name"]: a for a in view["apis"]}
    api = by_name["p-gpd-payments-api"]
    assert api["srcs"] == ["terraform", "live"]
    assert "Nel prodotto extra solo nel deployato" in api["diff"]
    assert "Backend solo nel deployato: https://ip-0123abcd/ws" in api["diff"]  # named value
    assert not any("dead.example.com" in d for d in api["diff"])  # serviceUrl overridden
    aks = next(t for t in api["targets"] if t["kind"] == "aks")
    assert aks["srcs"] == ["terraform", "helm", "live"]
    assert by_name["p-gpd-payments-helpdesk"]["diff"] == [
        "API definita nel codice ma assente dall'APIM"
    ]
    only = by_name["only-live"]
    assert only["srcs"] == ["live"] and only["targets"] == []  # localhost placeholder ignored
    assert view["products"]["gpd-payments"]["diff"] == [
        "Pubblicato nel codice: true, deployato: notPublished"
    ]
    assert view["products"]["extra"]["srcs"] == ["live"]
    assert {n["name"] for n in view["live"]["named_values"]} == {"nodo"}


# ---- masking ---------------------------------------------------------------------------------


def test_mask_hides_ips_and_guids_but_keeps_grouping() -> None:
    tok = ip_token("10.79.20.63")
    assert tok.startswith("ip-") and "10.79" not in tok
    assert mask_text("https://10.79.20.63/x and 10.79.20.63") == f"https://{tok}/x and {tok}"
    guid = "/subscriptions/bbe47ad4-08b3-4925-94c5-1278e5819b86/rg"
    assert mask_text(guid) == f"/subscriptions/{GUID_MASK}/rg"
    assert mask_data({"k": ["http://10.0.0.1"]}) == {"k": [f"http://{ip_token('10.0.0.1')}"]}
    assert mask_text("weuprod.gps.internal.platform.pagopa.it 1.2.3") == (
        "weuprod.gps.internal.platform.pagopa.it 1.2.3"
    )


def test_secret_value_stops_the_save() -> None:
    with pytest.raises(live_svc.SecretLeakError):
        live_svc.check_no_secrets({"named_values": [{"name": "k", "secret": True, "value": "s"}]})
    live_svc.check_no_secrets(_live_dump())


# ---- link to the EA Map ----------------------------------------------------------------------


def _nodes() -> dict[str, MapNode]:
    return {
        "area:gps": MapNode("area:gps", "area", "Posizioni Debitorie", None),
        "prod:gpd": MapNode("prod:gpd", "product", "GPD", "area:gps"),
        GPD: MapNode(GPD, "component", GPD, "prod:gpd"),
    }


def test_annotate_links_components_areas_and_folder_inference() -> None:
    view = merge_env("dev", build_env(_extracts(), "dev"), None)
    annotate(view, _nodes())
    by_name = {a["name"]: a for a in view["apis"]}
    pay = by_name["d-gpd-payments-api"]
    assert pay["components"] == [GPD]
    assert pay["area"] == {"id": "area:gps", "name": "Posizioni Debitorie"}
    assert pay["area_source"] == "component"
    assert pay["product"] == {"id": "prod:gpd", "name": "GPD"}
    mock = by_name["d-gpd-mock-api"]
    assert mock["components"] == [] and mock["area_source"] == "folder"
    assert view["products"]["gpd-payments"]["area"]["id"] == "area:gps"


# ---- jobs and API (real database) ------------------------------------------------------------


class FakeGitHub:
    def __init__(self, repos: dict[str, dict[str, str]]) -> None:
        self.repos = repos
        self.pushed = {r: NOW for r in repos}
        self.tree_calls: list[str] = []
        self.file_calls: list[tuple[str, int]] = []
        self.fail: set[str] = set()
        self.sha = "sha1"

    async def list_repos(self) -> list[RepoInfo]:
        return [
            RepoInfo(
                name=r,
                archived=False,
                fork=False,
                private=False,
                default_branch="main",
                pushed_at=self.pushed[r],
                description=None,
            )
            for r in self.repos
        ]

    async def get_tree(self, repo: str, branch: str) -> RepoTree:
        if repo in self.fail:
            raise SourceError(f"{repo} down")
        self.tree_calls.append(repo)
        return RepoTree(sha=self.sha, paths=list(self.repos[repo]), truncated=False)

    async def get_files(self, repo: str, branch: str, paths: list[str]) -> dict[str, str]:
        self.file_calls.append((repo, len(paths)))
        return {p: self.repos[repo][p] for p in paths if p in self.repos[repo]}

    def rate_limit_remaining(self) -> int | None:
        return None


async def _wipe_apim(session: AsyncSession) -> None:
    for model in (EaApimModel, EaApimRepoSnapshot, EaApimRun):
        await session.execute(delete(model))
    await session.execute(delete(FeatureVisibility).where(FeatureVisibility.key == "ea_apim"))
    await session.commit()


async def _seed_map(session: AsyncSession) -> None:
    from app.models.ea import EaNode

    for n in _nodes().values():
        session.add(
            EaNode(
                id=n.id,
                kind=n.kind,
                name=n.name,
                parent_id=n.parent_id,
                source="curated",
                status="active",
            )
        )
        await session.flush()
    await session.commit()


@pytest.fixture
async def db() -> AsyncIterator[AsyncSession]:
    async with TestSession() as session:
        await _wipe(session)
        await _wipe_apim(session)
        await _seed_map(session)
        yield session
        await _wipe_apim(session)
        await _wipe(session)


@pytest.fixture
def api_client() -> Iterator[AsyncClient]:
    app.dependency_overrides[get_db] = get_test_db
    yield AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    app.dependency_overrides.pop(get_db, None)


async def _enable(db: AsyncSession) -> None:
    db.add(FeatureVisibility(key="ea_apim", enabled=True))
    await db.commit()


async def _run_code(github: FakeGitHub) -> dict[str, Any]:
    async with TestSession() as s:
        run = await create_run(s, kind="code", trigger="manual", actor="t")
    return await run_code(run.id, github, TestSession)


async def test_endpoints_are_hidden_while_the_feature_is_off(
    db: AsyncSession, api_client: AsyncClient
) -> None:
    async with api_client as c:
        for path in (
            "/api/v1/ea/apim?env=prod",
            "/api/v1/ea/apim/runs",
            f"/api/v1/ea/apim/components/{GPD}",
        ):
            assert (await c.get(path)).status_code == 404
        assert (await c.post("/api/v1/ea/apim/sync", json={"kind": "code"})).status_code == 404
        feats = (await c.get("/api/v1/features")).json()["items"]
    assert next(f for f in feats if f["key"] == "ea_apim")["enabled"] is False
    assert next(f for f in feats if f["key"] == "ea_map")["enabled"] is True


async def test_code_job_builds_masked_models_and_the_api_serves_them(
    db: AsyncSession, api_client: AsyncClient
) -> None:
    await _enable(db)
    github = FakeGitHub({INFRA: INFRA_FILES, GPD: GPD_FILES})
    result = await _run_code(github)
    assert result["status"] == "success"
    async with TestSession() as s:
        run = await s.scalar(select(EaApimRun))
        assert run is not None and run.status == "success"
        assert run.stats["read"] == 2 and run.stats["apis_prod"] == 2
        snap = await s.get(EaApimRepoSnapshot, INFRA)
        assert snap is not None and "10.1.2.3" not in str(snap.extracted)
    # second pass fetched the file() policy
    assert (INFRA, 2) in github.file_calls  # the template and the file() policy
    async with api_client as c:
        body = (await c.get("/api/v1/ea/apim?env=prod")).json()
        comp = (await c.get(f"/api/v1/ea/apim/components/{GPD}")).json()
        runs = (await c.get("/api/v1/ea/apim/runs")).json()
    pay = next(a for a in body["apis"] if a["name"] == "p-gpd-payments-api")
    assert pay["components"] == [GPD] and pay["area"]["id"] == "area:gps"
    assert "10.1.2.3" not in str(body)
    assert body["meta"]["code_commit"] == "sha1" and body["meta"]["live_enabled"] is False
    assert {x["id"] for x in comp if x["env"] == "prod"} == {a["id"] for a in body["apis"]}
    assert {x["env"] for x in comp} == {"dev", "prod"}
    assert any(x["defined_here"] for x in comp)
    assert runs["code"]["status"] == "success" and runs["live"] is None


async def test_unchanged_repositories_are_reused_and_unreadable_ones_keep_their_picture(
    db: AsyncSession,
) -> None:
    await _enable(db)
    github = FakeGitHub({INFRA: INFRA_FILES, GPD: GPD_FILES})
    await _run_code(github)
    github.tree_calls.clear()
    second = await _run_code(github)  # pushed before the snapshot: no tree read at all
    assert second["status"] == "success" and github.tree_calls == []
    github.pushed[INFRA] = NOW + timedelta(days=1)
    github.fail = {INFRA}
    third = await _run_code(github)
    assert third["status"] == "partial"
    async with TestSession() as s:
        model = await s.get(EaApimModel, ("prod", "code"))
        assert model is not None and len(model.data["apis"]) == 2


async def test_one_run_per_kind_at_a_time(db: AsyncSession, api_client: AsyncClient) -> None:
    await _enable(db)
    async with TestSession() as s:
        await create_run(s, kind="code", trigger="manual", actor=None)
    async with TestSession() as s:
        with pytest.raises(ApimRunBusyError):
            await create_run(s, kind="code", trigger="manual", actor=None)
        await create_run(s, kind="live", trigger="manual", actor=None)  # other kind is free
    async with api_client as c:
        resp = await c.post("/api/v1/ea/apim/sync", json={"kind": "code"})
        assert resp.status_code == 409
        live = await c.post("/api/v1/ea/apim/sync", json={"kind": "live"})
        assert live.status_code == 409  # live reading off on this instance


async def test_stale_run_is_closed(db: AsyncSession) -> None:
    async with TestSession() as s:
        s.add(
            EaApimRun(
                kind="code", trigger="beat", status="running", started_at=NOW - timedelta(hours=3)
            )
        )
        await s.commit()
    async with TestSession() as s:
        await create_run(s, kind="code", trigger="manual", actor=None)
        statuses = sorted(r.status for r in await s.scalars(select(EaApimRun)))
    assert statuses == ["failed", "running"]


class FakeReader:
    def __init__(self, dumps: dict[str, dict[str, Any]], fail: set[str] | None = None) -> None:
        self.dumps = dumps
        self.fail = fail or set()

    async def dump(self, env: str, subscription: str) -> dict[str, Any]:
        if env in self.fail:
            raise live_svc.LiveError("403")
        return self.dumps[env]


async def test_live_job_stores_masked_dumps_and_skips_failing_envs(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient
) -> None:
    await _enable(db)
    monkeypatch.setattr(settings, "ea_apim_live_subscriptions", "dev=s1,uat=s2,prod=s3")
    leaky = {**_live_dump(), "named_values": [{"name": "k", "secret": True, "value": "x"}]}
    dump = {**_live_dump(), "backends": [{"id": "b", "url": "http://10.9.9.9"}]}
    reader = FakeReader({"prod": dump, "uat": leaky}, fail={"dev"})
    async with TestSession() as s:
        run = await create_run(s, kind="live", trigger="manual", actor=None)
    result = await live_svc.run_live(run.id, reader, TestSession)
    assert result["status"] == "partial"
    async with TestSession() as s:
        prod = await s.get(EaApimModel, ("prod", "live"))
        assert prod is not None and "10.9.9.9" not in str(prod.data)
        assert await s.get(EaApimModel, ("uat", "live")) is None  # secret: nothing saved
        assert await s.get(EaApimModel, ("dev", "live")) is None
    await _run_code(FakeGitHub({INFRA: INFRA_FILES, GPD: GPD_FILES}))
    async with api_client as c:
        body = (await c.get("/api/v1/ea/apim?env=prod")).json()
    assert body["live"]["available"] is True
    assert any(a["srcs"] == ["live"] for a in body["apis"])


def test_subscriptions_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ea_apim_live_subscriptions", " dev=a , prod=b ,bad, qa=c")
    assert live_svc.subscriptions() == {"dev": "a", "prod": "b"}


async def test_arm_reader_reads_everything_with_get_only() -> None:
    import httpx

    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith("/namedValues"):
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "name": "a",
                            "properties": {"displayName": "a", "secret": True, "value": "s"},
                        },
                        {"name": "b", "properties": {"displayName": "b", "value": "v"}},
                    ]
                },
            )
        if path.endswith("/backends"):
            return httpx.Response(200, json={"value": []})
        if path.endswith("/apis") and "/products/" not in path:
            return httpx.Response(
                200,
                json={
                    "value": [
                        {"name": "api1", "properties": {"path": "p", "isCurrent": True}},
                        {"name": "old", "properties": {"path": "p", "isCurrent": False}},
                    ]
                },
            )
        if path.endswith("/operations"):
            return httpx.Response(
                200, json={"value": [{"name": "op1", "properties": {"method": "GET"}}]}
            )
        if path.endswith("/products"):
            return httpx.Response(
                200, json={"value": [{"name": "pr", "properties": {"state": "published"}}]}
            )
        if path.endswith("/products/pr/apis"):
            return httpx.Response(200, json={"value": [{"name": "api1"}]})
        if path.endswith("/policies/policy"):
            return httpx.Response(404)
        return httpx.Response(500)

    async def token() -> str:
        return "t"

    reader = live_svc.ArmApimReader(
        token, httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    dump = await reader.dump("prod", "sub")
    await reader.aclose()
    assert {m for m, _ in calls} == {"GET"}
    assert dump["apim"] == "pagopa-p-apim"
    assert [n["value"] for n in dump["named_values"]] == [None, "v"]
    assert [a["id"] for a in dump["apis"]] == ["api1"]
    assert dump["products"][0]["apis"] == ["api1"]
    assert any("/resourceGroups/pagopa-p-api-rg/" in p for _, p in calls)
