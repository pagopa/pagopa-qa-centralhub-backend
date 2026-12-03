from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete

from app.deps import get_db
from app.main import app
from app.models.test_lifecycle import TlFeature, TlFeatureStatus, TlScope
from tests._db import TestSession, get_test_db


def _code() -> str:
    return "T" + uuid.uuid4().hex[:10]


@pytest.fixture(autouse=True)
def _use_test_db():
    app.dependency_overrides[get_db] = get_test_db
    yield
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
async def cleanup():
    ids: list[str] = []
    yield ids
    async with TestSession() as s:
        for sid in ids:
            await s.execute(delete(TlScope).where(TlScope.id == uuid.UUID(sid)))
        await s.commit()


async def _create(client, cleanup, code=None, **extra):
    resp = await client.post(
        "/api/v1/test-lifecycle/scopes",
        json={"area": "Core", "code": code or _code(), "name": "Ambito test", **extra},
    )
    if resp.status_code == 201:
        cleanup.append(resp.json()["id"])
    return resp


async def _add_feature(scope_id: str, status: TlFeatureStatus = TlFeatureStatus.DRAFT, n: int = 1):
    async with TestSession() as s:
        s.add(
            TlFeature(
                scope_id=uuid.UUID(scope_id),
                number=n,
                code=f"FEAT_{n:03d}_{uuid.uuid4().hex[:8]}",
                status=status,
                created_by="test@example.test",
            )
        )
        await s.commit()


async def test_create_scope_returns_201(client, cleanup):
    code = _code()
    resp = await _create(client, cleanup, code, area="Touchpoint")
    assert resp.status_code == 201
    body = resp.json()
    assert body["code"] == code
    assert body["area"] == "Touchpoint"
    assert body["feature_count"] == 0
    assert body["status_counts"] == {
        "draft": 0, "in_review": 0, "designed": 0, "implemented": 0
    }


@pytest.mark.parametrize("bad", ["1abc", "FdR-3", "a", "A" * 21])
async def test_create_scope_rejects_invalid_code(client, cleanup, bad):
    resp = await _create(client, cleanup, bad)
    assert resp.status_code == 422


async def test_create_scope_duplicate_code_case_insensitive_returns_409(client, cleanup):
    code = _code()
    assert (await _create(client, cleanup, code)).status_code == 201
    resp = await _create(client, cleanup, code.lower())
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "scope_code_conflict"


async def test_scope_code_can_change_with_features_that_have_nothing_published(
    client, cleanup
):
    # the features inserted here have no revision: they can always be adapted
    scope = (await _create(client, cleanup)).json()
    await _add_feature(scope["id"])
    new = _code()
    resp = await client.patch(
        f"/api/v1/test-lifecycle/scopes/{scope['id']}", json={"code": new}
    )
    assert resp.status_code == 200 and resp.json()["code"] == new


async def test_scope_code_editable_without_features_and_conflict(client, cleanup):
    a = (await _create(client, cleanup)).json()
    b = (await _create(client, cleanup)).json()
    new = _code()
    ok = await client.patch(f"/api/v1/test-lifecycle/scopes/{a['id']}", json={"code": new})
    assert ok.status_code == 200 and ok.json()["code"] == new
    dup = await client.patch(
        f"/api/v1/test-lifecycle/scopes/{b['id']}", json={"code": new.upper()}
    )
    assert dup.status_code == 409
    assert dup.json()["detail"]["code"] == "scope_code_conflict"


async def test_scope_name_editable_with_features(client, cleanup):
    scope = (await _create(client, cleanup)).json()
    await _add_feature(scope["id"])
    resp = await client.patch(
        f"/api/v1/test-lifecycle/scopes/{scope['id']}",
        json={"name": "Nuovo nome", "code": scope["code"]},
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Nuovo nome"


async def test_patch_unknown_scope_returns_404(client):
    resp = await client.patch(
        f"/api/v1/test-lifecycle/scopes/{uuid.uuid4()}", json={"name": "x"}
    )
    assert resp.status_code == 404


async def test_list_scopes_includes_status_counts(client, cleanup):
    scope = (await _create(client, cleanup)).json()
    await _add_feature(scope["id"], TlFeatureStatus.DRAFT, 1)
    await _add_feature(scope["id"], TlFeatureStatus.DRAFT, 2)
    await _add_feature(scope["id"], TlFeatureStatus.DESIGNED, 3)
    resp = await client.get("/api/v1/test-lifecycle/scopes")
    assert resp.status_code == 200
    row = next(r for r in resp.json() if r["id"] == scope["id"])
    assert row["feature_count"] == 3
    assert row["status_counts"] == {
        "draft": 2, "in_review": 0, "designed": 1, "implemented": 0
    }


async def test_scope_jira_fields_round_trip(client, cleanup):
    resp = await _create(
        client, cleanup, _code(), jira_qa_epic_key="PQ-495", jira_component=" FDR "
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["jira_qa_epic_key"] == "PQ-495"
    assert body["jira_component"] == "FDR"
    url = f"/api/v1/test-lifecycle/scopes/{body['id']}"
    resp = await client.patch(url, json={"jira_qa_epic_key": None})
    assert resp.status_code == 200, resp.text
    assert resp.json()["jira_qa_epic_key"] is None


@pytest.mark.parametrize("bad", ["CHK-1", "PQ1", "pq-12"])
async def test_scope_epic_key_format(client, cleanup, bad):
    resp = await _create(client, cleanup, _code(), jira_qa_epic_key=bad)
    assert resp.status_code == 422


async def test_area_is_required_and_limited_to_the_served_areas(client, cleanup):
    resp = await client.post(
        "/api/v1/test-lifecycle/scopes", json={"code": _code(), "name": "Senza area"}
    )
    assert resp.status_code == 422
    for bad in ["", "Nodo"]:
        assert (await _create(client, cleanup, area=bad)).status_code == 422
    resp = await _create(client, cleanup, area=" touchpoint ")
    assert resp.status_code == 201, resp.text
    assert resp.json()["area"] == "Touchpoint"
    scope_id = resp.json()["id"]
    resp = await client.patch(f"/api/v1/test-lifecycle/scopes/{scope_id}", json={"area": None})
    assert resp.status_code == 422
    resp = await client.patch(f"/api/v1/test-lifecycle/scopes/{scope_id}", json={"area": "Altro"})
    assert resp.status_code == 422


async def test_an_empty_team_owner_is_the_area(client, cleanup):
    resp = await _create(client, cleanup, area="Core", owner_team="  ")
    assert resp.status_code == 201, resp.text
    assert resp.json()["owner_team"] == "Core"
    scope_id = resp.json()["id"]
    url = f"/api/v1/test-lifecycle/scopes/{scope_id}"
    # a team owner that follows the area keeps following it
    resp = await client.patch(url, json={"area": "Touchpoint"})
    assert resp.json()["owner_team"] == "Touchpoint"
    # a different team is kept, also when the area changes
    resp = await client.patch(url, json={"owner_team": "Team Pagamenti"})
    assert resp.json()["owner_team"] == "Team Pagamenti"
    assert (await client.patch(url, json={"area": "Core"})).json()["owner_team"] == "Team Pagamenti"
    # cleared: back to the area
    assert (await client.patch(url, json={"owner_team": ""})).json()["owner_team"] == "Core"


async def test_a_new_scope_card_goes_after_the_others(client, cleanup):
    first = (await _create(client, cleanup)).json()
    second = (await _create(client, cleanup)).json()
    assert second["position"] > first["position"]


async def test_reorder_scopes_sets_the_order_of_the_cards(client, cleanup):
    ids = [(await _create(client, cleanup, code=f"Z{i}" + _code())).json()["id"] for i in range(3)]
    order = [ids[2], ids[0], ids[1]]
    resp = await client.put("/api/v1/test-lifecycle/scopes/order", json={"scope_ids": order})
    assert resp.status_code == 200, resp.text
    listed = [r["id"] for r in resp.json() if r["id"] in ids]
    assert listed == order
    rows = (await client.get("/api/v1/test-lifecycle/scopes")).json()
    listed = [r["id"] for r in rows if r["id"] in ids]
    assert listed == order


async def test_reorder_scopes_refuses_unknown_or_repeated_scopes(client, cleanup):
    scope_id = (await _create(client, cleanup)).json()["id"]
    url = "/api/v1/test-lifecycle/scopes/order"
    resp = await client.put(url, json={"scope_ids": [scope_id, str(uuid.uuid4())]})
    assert resp.status_code == 404
    assert (await client.put(url, json={"scope_ids": [scope_id, scope_id]})).status_code == 422
    assert (await client.put(url, json={"scope_ids": []})).status_code == 422
