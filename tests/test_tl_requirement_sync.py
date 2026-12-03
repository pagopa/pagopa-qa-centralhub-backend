# ruff: noqa: S101, F811
"""Import and synchronisation of BRD / SRS documents from Confluence."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from app.models.test_lifecycle import TlRequirement, TlScenarioContent
from tests._db import TestSession
from tests.test_tl_features import (  # noqa: F401
    BASE,
    _new_feature,
    _new_scenario,
    _use_test_db,
    actor,
    scope,
)
from tests.tl_fakes import FakeConfluenceClient, install_fake_confluence
from tests.tl_test_object_fixtures import drop_test_object, link_test_object

FIXTURES = Path(__file__).parent / "fixtures" / "requirements"


class Initiative:
    """A test object (with one linked scope) and an initiative prefix whose documents are tested."""

    def __init__(
        self, scope_, test_object: dict, prefix: str, fake: FakeConfluenceClient
    ) -> None:
        self.scope = scope_
        self.test_object = test_object
        self.prefix = prefix
        self.fake = fake

    def page(self, name: str) -> str:
        return (FIXTURES / name).read_text(encoding="utf-8").replace("PFM-1", self.prefix)

    def add_page(self, page_id: str, name: str, *, mutate=None) -> str:
        storage = self.page(name)
        if mutate:
            storage = mutate(storage)
        self.fake.add_page(page_id, f"Page {page_id}", storage)
        return f"https://pagopa.atlassian.net/wiki/spaces/PPR/pages/{page_id}/Doc"


@pytest.fixture
async def initiative(client, scope, monkeypatch):
    prefix = "S" + uuid.uuid4().hex[:6].upper() + "-1"
    test_object = await link_test_object(client, scope)
    fake = install_fake_confluence(monkeypatch, FakeConfluenceClient())
    yield Initiative(scope, test_object, prefix, fake)
    await drop_test_object(test_object)


async def _add_document(client, init: Initiative, kind: str, url: str):
    return await client.post(
        f"{BASE}/test-objects/{init.test_object['id']}/documents",
        json={"kind": kind, "url": url, "actor_email": "a@example.test"},
    )


async def _sync(client, document_id: str):
    return await client.post(
        f"{BASE}/documents/{document_id}/sync", json={"actor_email": "a@example.test"}
    )


async def _brd(client, init: Initiative, page_id="9001", **kw):
    url = init.add_page(page_id, "brd_pfm1.xhtml", **kw)
    doc = (await _add_document(client, init, "brd", url)).json()
    return doc, url


async def _requirements(client, init: Initiative):
    return (await client.get(f"{BASE}/test-objects/{init.test_object['id']}/requirements")).json()


async def _count(test_object_id: str) -> int:
    async with TestSession() as s:
        return (
            await s.execute(
                select(func.count())
                .select_from(TlRequirement)
                .where(TlRequirement.test_object_id == uuid.UUID(test_object_id))
            )
        ).scalar_one()


async def test_first_sync_inserts_every_requirement(client, initiative):
    doc, _ = await _brd(client, initiative)
    assert doc["kind"] == "brd"
    assert doc["confluence_page_id"] == "9001"
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 200, resp.text
    diff = resp.json()["diff"]
    assert len(diff["added"]) == 14
    assert diff["changed"] == [] and diff["removed"] == []
    rows = await _requirements(client, initiative)
    assert len(rows) == 14
    assert {r["origin"] for r in rows} == {"document"}
    assert {r["doc_state"] for r in rows} == {"in_sync"}
    assert all(r["code"].startswith(f"{initiative.prefix}_BRD_") for r in rows)
    assert all(r["importance"] == "must" for r in rows)


async def test_second_identical_sync_records_an_empty_acknowledged_diff(client, initiative):
    doc, _ = await _brd(client, initiative)
    await _sync(client, doc["id"])
    resp = await _sync(client, doc["id"])
    assert resp.json()["diff"] == {"added": [], "changed": [], "removed": []}
    assert resp.json()["acknowledged_at"] is not None
    assert await _count(initiative.test_object["id"]) == 14


async def test_changed_requirement_is_marked_with_before_and_after(client, initiative):
    doc, _ = await _brd(client, initiative)
    await _sync(client, doc["id"])
    initiative.fake.pages["9001"]["storage"] = initiative.fake.pages["9001"]["storage"].replace(
        "Monitoraggio e Compensazioni", "Monitoraggio e Compensazioni v2"
    )
    resp = await _sync(client, doc["id"])
    changed = resp.json()["diff"]["changed"]
    assert [c["code"] for c in changed] == [f"{initiative.prefix}_BRD_02"]
    assert changed[0]["before"]["title"] == "Monitoraggio e Compensazioni"
    assert changed[0]["after"]["title"] == "Monitoraggio e Compensazioni v2"
    row = next(r for r in await _requirements(client, initiative) if r["code"].endswith("_BRD_02"))
    assert row["doc_state"] == "changed"
    assert row["title"] == "Monitoraggio e Compensazioni v2"
    assert row["review_needed"] is False  # no scenario carries its tag


async def test_changed_requirement_with_tagged_scenarios_needs_a_review(client, initiative, actor):
    doc, _ = await _brd(client, initiative)
    await _sync(client, doc["id"])
    feat = await _new_feature(client, initiative.scope, actor)
    scenario = await _new_scenario(client, feat, actor)
    async with TestSession() as s:
        await s.execute(
            update(TlScenarioContent)
            .where(TlScenarioContent.scenario_id == uuid.UUID(scenario["id"]))
            .values(extra_tags=["runnable", f"{initiative.prefix.lower()}_brd_02"])
        )
        await s.commit()
    initiative.fake.pages["9001"]["storage"] = initiative.fake.pages["9001"]["storage"].replace(
        "console di monitoraggio dedicata", "console di monitoraggio nuova"
    )
    await _sync(client, doc["id"])
    row = next(r for r in await _requirements(client, initiative) if r["code"].endswith("_BRD_02"))
    assert row["doc_state"] == "changed"
    assert row["review_needed"] is True


async def test_unacknowledged_change_survives_a_new_identical_sync(client, initiative):
    doc, _ = await _brd(client, initiative)
    await _sync(client, doc["id"])
    initiative.fake.pages["9001"]["storage"] = initiative.fake.pages["9001"]["storage"].replace(
        "Gestione Carrello", "Gestione Carrello v2"
    )
    await _sync(client, doc["id"])
    again = await _sync(client, doc["id"])
    assert again.json()["diff"]["changed"] == []
    row = next(r for r in await _requirements(client, initiative) if r["code"].endswith("_BRD_14"))
    assert row["doc_state"] == "changed"
    ack = await client.post(f"{BASE}/requirements/{row['id']}/acknowledge")
    assert ack.json()["doc_state"] == "in_sync"


async def test_removed_requirement_is_kept_as_missing_and_comes_back(client, initiative):
    doc, _ = await _brd(client, initiative)
    await _sync(client, doc["id"])
    original = initiative.fake.pages["9001"]["storage"]
    initiative.fake.pages["9001"]["storage"] = original.replace(
        f"{initiative.prefix}_BRD_09", f"{initiative.prefix}_BRD_99"
    )
    resp = await _sync(client, doc["id"])
    assert resp.json()["diff"]["removed"] == [f"{initiative.prefix}_BRD_09"]
    rows = {r["code"]: r for r in await _requirements(client, initiative)}
    assert rows[f"{initiative.prefix}_BRD_09"]["doc_state"] == "missing_in_document"
    assert f"{initiative.prefix}_BRD_99" in rows
    initiative.fake.pages["9001"]["storage"] = original
    await _sync(client, doc["id"])
    rows = {r["code"]: r for r in await _requirements(client, initiative)}
    assert rows[f"{initiative.prefix}_BRD_09"]["doc_state"] == "in_sync"


async def test_manual_requirements_are_not_touched_by_a_sync(client, initiative):
    manual = await client.post(
        f"{BASE}/test-objects/{initiative.test_object['id']}/requirements",
        json={
            "kind": "brd",
            "code": f"{initiative.prefix}_BRD_50",
            "title": "Manual",
            "importance": "could",
        },
    )
    assert manual.status_code == 201
    doc, _ = await _brd(client, initiative)
    await _sync(client, doc["id"])
    rows = {r["code"]: r for r in await _requirements(client, initiative)}
    assert rows[f"{initiative.prefix}_BRD_50"]["origin"] == "manual"
    assert rows[f"{initiative.prefix}_BRD_50"]["doc_state"] is None


async def test_sync_sets_the_document_initiative(client, initiative):
    doc, _ = await _brd(client, initiative)
    assert doc["initiative"] is None  # not known before the first sync
    assert (await _sync(client, doc["id"])).status_code == 200
    docs = (
        await client.get(f"{BASE}/test-objects/{initiative.test_object['id']}/documents")
    ).json()
    assert [d["initiative"] for d in docs] == [initiative.prefix]


async def test_the_initiative_is_the_prefix_the_document_uses_not_the_scope_s(client, initiative):
    doc, _ = await _brd(client, initiative, mutate=lambda s: s.replace(initiative.prefix, "ZZZ-9"))
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 200, resp.text
    rows = await _requirements(client, initiative)
    assert len(rows) == 14
    assert {r["initiative"] for r in rows} == {"ZZZ-9"}


async def test_a_code_of_another_initiative_is_skipped_with_a_warning(client, initiative):
    other = f"{initiative.prefix}_BRD_03"
    doc, _ = await _brd(client, initiative, mutate=lambda s: s.replace(other, "ZZZ-9_BRD_03"))
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 200, resp.text
    assert len(await _requirements(client, initiative)) == 13
    assert any("ZZZ-9_BRD_03" in w for w in resp.json()["warnings"])


async def test_the_initiative_comes_from_the_title_when_no_code_is_standard(client, initiative):
    initiative.fake.add_page(
        "9300",
        f"SRS [{initiative.prefix} Something]",
        "<table><tbody><tr><th>ID</th><th>Requirement</th><th>Type</th><th>Importance</th></tr>"
        "<tr><td>REQ-1</td><td>Free text</td><td>F</td><td>MUST</td></tr></tbody></table>",
    )
    url = "https://pagopa.atlassian.net/wiki/spaces/PPR/pages/9300/Doc"
    doc = (await _add_document(client, initiative, "srs", url)).json()
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 200, resp.text
    rows = await _requirements(client, initiative)
    assert rows[0]["code"].startswith(f"{initiative.prefix}_X_")


async def test_a_document_without_an_inferable_initiative_asks_for_it(client, initiative):
    initiative.fake.add_page(
        "9301",
        "Untitled",
        "<table><tbody><tr><th>ID</th><th>Requirement</th><th>Type</th><th>Importance</th></tr>"
        "<tr><td>REQ-1</td><td>Free text</td><td>F</td><td>MUST</td></tr></tbody></table>",
    )
    url = "https://pagopa.atlassian.net/wiki/spaces/PPR/pages/9301/Doc"
    doc = (await _add_document(client, initiative, "srs", url)).json()
    refused = await _sync(client, doc["id"])
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "initiative_required"
    assert await _count(initiative.test_object["id"]) == 0
    given = await client.post(
        f"{BASE}/documents/{doc['id']}/sync",
        json={"actor_email": "a@example.test", "initiative": initiative.prefix},
    )
    assert given.status_code == 200, given.text
    rows = await _requirements(client, initiative)
    assert rows[0]["code"] == f"{initiative.prefix}_X_REQ-1"


async def test_an_initiative_must_have_the_standard_shape(client, initiative):
    doc, _ = await _brd(client, initiative)
    resp = await client.post(
        f"{BASE}/documents/{doc['id']}/sync",
        json={"actor_email": "a@example.test", "initiative": "not an initiative"},
    )
    assert resp.status_code == 422


async def test_a_confluence_error_writes_nothing(client, initiative):
    doc, _ = await _brd(client, initiative)
    initiative.fake.fail_once("get_page", 500, "boom")
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 502
    assert resp.json()["detail"]["code"] == "confluence_error"
    assert await _count(initiative.test_object["id"]) == 0


async def test_a_page_without_a_table_fails_cleanly(client, initiative):
    initiative.fake.add_page("9002", "Empty", "<h1>Nothing</h1>")
    url = "https://pagopa.atlassian.net/wiki/spaces/PPR/pages/9002/Empty"
    doc = (await _add_document(client, initiative, "brd", url)).json()
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 422
    assert await _count(initiative.test_object["id"]) == 0


async def test_the_same_code_in_two_srs_documents_is_a_conflict(client, initiative):
    url_a = initiative.add_page("9101", "srs_filled.xhtml")
    url_b = initiative.add_page("9102", "srs_filled.xhtml")
    doc_a = (await _add_document(client, initiative, "srs", url_a)).json()
    doc_b = (await _add_document(client, initiative, "srs", url_b)).json()
    assert (await _sync(client, doc_a["id"])).status_code == 200
    resp = await _sync(client, doc_b["id"])
    assert resp.status_code == 409
    assert f"{initiative.prefix}_SRS_01" in resp.json()["detail"]["message"]


async def test_nonstandard_srs_ids_are_imported_and_flagged(client, initiative):
    url = initiative.add_page("9101", "srs_filled.xhtml")
    doc = (await _add_document(client, initiative, "srs", url)).json()
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 200, resp.text
    rows = {r["code"]: r for r in await _requirements(client, initiative)}
    odd = next(r for r in rows.values() if r["doc_ref"] == "REQ-17")
    assert odd["nonstandard_code"] is True
    assert odd["code"].startswith(f"{initiative.prefix}_")  # namespaced: it cannot clash elsewhere
    assert rows[f"{initiative.prefix}_SRS_01"]["nonstandard_code"] is False
    assert rows[f"{initiative.prefix}_SRS_01"]["jira_issue"] == "PQ-10"
    assert rows[f"{initiative.prefix}_SRS_02"]["req_type"] == "NF"
    assert resp.json()["warnings"]  # unknown importance of SRS_03


async def test_a_second_brd_of_the_same_initiative_is_rejected(client, initiative):
    first, _ = await _brd(client, initiative, "9001")
    assert (await _sync(client, first["id"])).status_code == 200
    second, _ = await _brd(client, initiative, "9003")
    resp = await _sync(client, second["id"])
    assert resp.status_code == 409
    assert initiative.prefix in resp.json()["detail"]["message"]
    assert await _count(initiative.test_object["id"]) == 14


async def test_a_brd_of_another_initiative_coexists(client, initiative):
    first, _ = await _brd(client, initiative, "9001")
    assert (await _sync(client, first["id"])).status_code == 200
    other = "B" + uuid.uuid4().hex[:6].upper() + "-2"
    url = initiative.add_page(
        "9004", "brd_pfm1.xhtml", mutate=lambda s: s.replace(initiative.prefix, other)
    )
    second = (await _add_document(client, initiative, "brd", url)).json()
    assert (await _sync(client, second["id"])).status_code == 200
    rows = await _requirements(client, initiative)
    assert len(rows) == 28
    assert {r["initiative"] for r in rows} == {initiative.prefix, other}


async def test_invalid_url_and_unknown_test_object(client, initiative):
    bad = await _add_document(client, initiative, "brd", "https://example.test/nothing")
    assert bad.status_code == 422
    resp = await client.post(
        f"{BASE}/test-objects/{uuid.uuid4()}/documents",
        json={"kind": "brd", "url": "https://x.test/wiki/spaces/A/pages/1/B", "actor_email": "a"},
    )
    assert resp.status_code == 404


async def test_deleting_a_document_keeps_its_requirements_as_manual(client, initiative):
    doc, _ = await _brd(client, initiative)
    await _sync(client, doc["id"])
    assert (await client.delete(f"{BASE}/documents/{doc['id']}")).status_code == 204
    rows = await _requirements(client, initiative)
    assert len(rows) == 14
    assert {r["origin"] for r in rows} == {"manual"}
    assert {r["doc_state"] for r in rows} == {None}


async def test_sync_history_and_acknowledge(client, initiative):
    doc, _ = await _brd(client, initiative)
    first = (await _sync(client, doc["id"])).json()
    assert first["acknowledged_at"] is None  # it added requirements: someone should look
    syncs = (await client.get(f"{BASE}/test-objects/{initiative.test_object['id']}/syncs")).json()
    assert [s["id"] for s in syncs] == [first["id"]]
    ack = await client.post(f"{BASE}/syncs/{first['id']}/acknowledge")
    assert ack.status_code == 200
    assert ack.json()["acknowledged_at"] is not None


async def test_link_suggestions_come_from_the_srs_text_and_link_nothing(client, initiative):
    brd_url = initiative.add_page("9001", "brd_pfm1.xhtml")
    srs_url = initiative.add_page("9101", "srs_filled.xhtml")
    brd = (await _add_document(client, initiative, "brd", brd_url)).json()
    srs = (await _add_document(client, initiative, "srs", srs_url)).json()
    await _sync(client, brd["id"])
    await _sync(client, srs["id"])
    resp = await client.get(f"{BASE}/test-objects/{initiative.test_object['id']}/link-suggestions")
    assert resp.status_code == 200
    pairs = {(s["srs_code"], s["brd_code"]) for s in resp.json()}
    assert (f"{initiative.prefix}_SRS_01", f"{initiative.prefix}_BRD_03") in pairs
    rows = await _requirements(client, initiative)
    assert all(r["brd_ids"] == [] for r in rows)


async def test_the_same_free_text_srs_id_in_two_initiatives_is_not_a_clash(client, initiative):
    url_a = initiative.add_page("9201", "srs_filled.xhtml")
    doc_a = (await _add_document(client, initiative, "srs", url_a)).json()
    assert (await _sync(client, doc_a["id"])).status_code == 200
    other = "B" + uuid.uuid4().hex[:6].upper() + "-2"
    url_b = initiative.add_page(
        "9202", "srs_filled.xhtml", mutate=lambda s: s.replace(initiative.prefix, other)
    )
    doc_b = (await _add_document(client, initiative, "srs", url_b)).json()
    resp = await _sync(client, doc_b["id"])
    assert resp.status_code == 200, resp.text
    odd = [r for r in await _requirements(client, initiative) if r["doc_ref"] == "REQ-17"]
    assert len(odd) == 2
    assert {r["initiative"] for r in odd} == {initiative.prefix, other}


async def test_a_very_long_free_text_id_does_not_break_the_import(client, initiative):
    url = initiative.add_page(
        "9203", "srs_filled.xhtml", mutate=lambda s: s.replace("REQ-17", "L" * 200)
    )
    doc = (await _add_document(client, initiative, "srs", url)).json()
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 200, resp.text
    long_row = next(
        r for r in await _requirements(client, initiative) if r["doc_ref"].startswith("LLLL")
    )
    assert len(long_row["code"]) <= 64 and len(long_row["doc_ref"]) <= 128
    assert (await _sync(client, doc["id"])).status_code == 200  # and it can be synced again


async def test_a_document_that_adopts_the_code_the_user_assigned_can_be_synced_again(
    client, initiative
):
    url = initiative.add_page("9204", "srs_filled.xhtml")
    doc = (await _add_document(client, initiative, "srs", url)).json()
    await _sync(client, doc["id"])
    odd = next(r for r in await _requirements(client, initiative) if r["doc_ref"] == "REQ-17")
    assigned = f"{initiative.prefix}_SRS_17"
    patched = await client.patch(f"{BASE}/requirements/{odd['id']}", json={"code": assigned})
    assert patched.status_code == 200, patched.text
    # the author fixes the page: the id becomes the code the user chose
    initiative.fake.pages["9204"]["storage"] = initiative.fake.pages["9204"]["storage"].replace(
        "REQ-17", assigned
    )
    before = await _count(initiative.test_object["id"])
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 200, resp.text
    assert await _count(initiative.test_object["id"]) == before
    row = next(r for r in await _requirements(client, initiative) if r["id"] == odd["id"])
    assert row["doc_ref"] == assigned and row["code"] == assigned
    assert row["nonstandard_code"] is False


async def test_a_document_deleted_while_confluence_is_read_is_a_clean_404(client, initiative):
    doc, _ = await _brd(client, initiative)
    real = initiative.fake.get_page

    async def vanishing(page_id):
        page = await real(page_id)
        await client.delete(f"{BASE}/documents/{doc['id']}")
        return page

    initiative.fake.get_page = vanishing
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 404
    assert await _count(initiative.test_object["id"]) == 0


async def test_tagged_scenarios_of_every_scope_of_the_test_object_trigger_a_review(
    client, initiative, actor
):
    doc, _ = await _brd(client, initiative)
    await _sync(client, doc["id"])
    second = (
        await client.post(
            f"{BASE}/scopes",
            json={"area": "Core",
                "code": "S" + uuid.uuid4().hex[:7],
                "name": "Second",
                "repo_folder": "f/second",
                "test_object": initiative.test_object["name"],
            },
        )
    ).json()
    try:
        feat = await _new_feature(client, second, actor)
        scenario = await _new_scenario(client, feat, actor)
        async with TestSession() as s:
            await s.execute(
                update(TlScenarioContent)
                .where(TlScenarioContent.scenario_id == uuid.UUID(scenario["id"]))
                .values(extra_tags=["runnable", f"{initiative.prefix.lower()}_brd_02"])
            )
            await s.commit()
        initiative.fake.pages["9001"]["storage"] = initiative.fake.pages["9001"][
            "storage"
        ].replace("console di monitoraggio dedicata", "console di monitoraggio nuova")
        await _sync(client, doc["id"])
        row = next(
            r for r in await _requirements(client, initiative) if r["code"].endswith("_BRD_02")
        )
        assert row["review_needed"] is True
    finally:
        await _drop_scope(second["id"])


async def _drop_scope(scope_id: str) -> None:
    from sqlalchemy import delete

    from app.models.test_lifecycle import TlScope

    async with TestSession() as s:
        await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(scope_id)))
        await s.commit()


def test_infer_initiative_majority_and_title_fallback() -> None:
    from app.services.test_lifecycle.requirement_sync import infer_initiative

    codes = ["PFM-1_BRD_01", "PFM-1_BRD_02", "PFM-X_BRD_01", "REQ-3"]
    assert infer_initiative(codes, None) == "PFM-1"
    assert infer_initiative(["A-1_BRD_01", "b-2_BRD_01"], None) == "A-1"  # tie: the first
    assert infer_initiative(["REQ-3"], "BRD [PFM-9 Something]") == "PFM-9"
    assert infer_initiative(["REQ-3"], "No brackets here") is None


async def test_a_page_whose_codes_all_belong_to_another_initiative_is_refused(client, initiative):
    doc, _ = await _brd(client, initiative)
    assert (await _sync(client, doc["id"])).status_code == 200
    initiative.fake.pages["9001"]["storage"] = initiative.fake.pages["9001"]["storage"].replace(
        initiative.prefix, "ZZZ-7"
    )
    resp = await _sync(client, doc["id"])
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "initiative_mismatch"
    assert "ZZZ-7" in resp.json()["detail"]["message"]
    rows = await _requirements(client, initiative)
    assert {r["doc_state"] for r in rows} == {"in_sync"}  # nothing was flagged as removed
    forced = await client.post(
        f"{BASE}/documents/{doc['id']}/sync",
        json={"actor_email": "a@example.test", "initiative": "ZZZ-7"},
    )
    assert forced.status_code == 200, forced.text  # an explicit initiative fixes it on purpose
