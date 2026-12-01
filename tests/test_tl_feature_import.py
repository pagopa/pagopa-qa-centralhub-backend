# ruff: noqa: S101, F811
"""Create from file, Task 3: preview and creation of a feature from a feature file."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select

from app.models.audit_log import AuditLog
from app.models.test_lifecycle import TlFeature, TlScope
from app.services.test_lifecycle.branch_sync_rules import default_branch_name
from tests._db import TestSession
from tests.test_tl_features import (  # noqa: F401  (fixture riusate)
    BASE,
    _new_feature,
    _use_test_db,
    actor,
    scope,
)
from tests.test_tl_import_git import FILE, PATH, URL, git  # noqa: F401

NO_SCENARIOS = "#language: it\nFunzionalità: Vuota\n  Solo descrizione.\n"


def _upload(content=FILE, filename="recupero.feature"):
    return {"source": "upload", "filename": filename, "content": content}


async def _preview(client, scope, actor, source):
    return await client.post(
        f"{BASE}/features/import-preview",
        json={"scope_id": scope["id"], "actor_email": actor["email"], **source},
    )


async def _create(client, scope, actor, source, title="Recupero FdR", **extra):
    return await client.post(
        f"{BASE}/features/import",
        json={
            "scope_id": scope["id"],
            "title": title,
            "actor_email": actor["email"],
            **source,
            **extra,
        },
    )


async def _count_features(scope):
    async with TestSession() as s:
        return (
            await s.execute(
                select(func.count())
                .select_from(TlFeature)
                .where(TlFeature.scope_id == uuid.UUID(scope["id"]))
            )
        ).scalar_one()


async def _next_number(scope):
    async with TestSession() as s:
        return (await s.get(TlScope, uuid.UUID(scope["id"]))).next_feature_number


async def test_preview_upload_writes_nothing(client, scope, actor):
    resp = await _preview(client, scope, actor, _upload())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["title"] == "Recupero FdR pubblicati per organizzazione"
    assert body["scenarios"] == ["Recupero di tutti i FdR pubblicati", "Recupero filtrato"]
    assert body["has_header"] is False and body["source_path"] is None
    assert body["existing_feature"] is None and body["ignored_tags"] == []
    assert await _count_features(scope) == 0


async def test_preview_git_returns_source_path(client, scope, actor, git):
    resp = await _preview(client, scope, actor, {"source": "git", "url": URL})
    assert resp.status_code == 200, resp.text
    assert resp.json()["source_path"] == PATH


async def test_preview_flags_a_file_already_in_the_hub(client, scope, actor):
    feat = await _new_feature(client, scope, actor)
    resp = await _preview(client, scope, actor, _upload(f"# qa-hub: {feat['code']}\n" + FILE))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["has_header"] is True
    assert body["existing_feature"] == {"id": feat["id"], "code": feat["code"]}


async def test_preview_with_unknown_header_is_not_in_the_hub(client, scope, actor):
    resp = await _preview(client, scope, actor, _upload("# qa-hub: NOPE_999\n" + FILE))
    assert resp.json()["existing_feature"] is None
    assert resp.json()["has_header"] is False  # an unknown code counts as no header


async def test_create_from_upload(client, scope, actor):
    resp = await _create(client, scope, actor, _upload(), title="Recupero modificato")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["replaced"] == 0 and body["ignored_tags"] == []
    detail = body["feature"]
    rev = detail["working_revision"]
    assert rev["title"] == "Recupero modificato"
    code = scope["code"].upper()
    assert [s["tag"] for s in rev["scenarios"]] == [f"@{code}_001_01", f"@{code}_001_02"]
    src = detail["import_source"]
    assert src["origin"] == "upload" and src["filename"] == "recupero.feature"
    assert "path" not in src
    assert rev["work_branch"] is None
    async with TestSession() as s:
        actions = set(
            (
                await s.execute(
                    select(AuditLog.action).where(AuditLog.resource_id == detail["id"])
                )
            ).scalars()
        )
    assert {"tl.feature.created", "tl.feature.imported"} <= actions


async def test_create_takes_the_test_type_from_the_file(client, scope, actor):
    text = FILE.replace(
        "@fdr3_011_Recupero_FdR_Pubblicati_Organizzazione\n",
        "@fdr3_011_Recupero_FdR_Pubblicati_Organizzazione @e2e\n",
    )
    resp = await _create(client, scope, actor, _upload(text))
    assert resp.json()["feature"]["test_type"] == "e2e"
    resp = await _create(client, scope, actor, _upload(text), test_type="api")
    assert resp.json()["feature"]["test_type"] == "api"  # the person's choice wins


async def test_create_from_git_opens_the_working_branch(client, scope, actor, git):
    resp = await _create(client, scope, actor, {"source": "git", "url": URL})
    assert resp.status_code == 201, resp.text
    detail = resp.json()["feature"]
    assert detail["import_source"]["path"] == PATH
    branch = default_branch_name(detail["code"], 1)
    assert detail["working_revision"]["work_branch"] == branch
    assert branch in git.branches
    assert detail["file_path"] == PATH


async def test_create_accepts_target_path(client, scope, actor):
    resp = await _create(client, scope, actor, _upload(), target_path="src/x/new.feature")
    assert resp.status_code == 201, resp.text
    assert resp.json()["feature"]["target_path"] == "src/x/new.feature"
    before = await _count_features(scope)
    resp = await _create(client, scope, actor, _upload(), target_path="src/x/new.feature")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "path_in_use"
    assert await _count_features(scope) == before


async def test_create_with_parse_error_leaves_nothing(client, scope, actor):
    number = await _next_number(scope)
    resp = await _create(client, scope, actor, _upload(NO_SCENARIOS))
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "import_parse_error"
    assert await _count_features(scope) == 0
    assert await _next_number(scope) == number


async def test_create_from_missing_git_file_leaves_nothing(client, scope, actor, git):
    resp = await _create(
        client, scope, actor, {"source": "git", "url": URL.replace("FEAT_011", "FEAT_404")}
    )
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "import_file_not_found"
    assert await _count_features(scope) == 0


async def test_create_refuses_a_file_already_in_the_hub(client, scope, actor):
    feat = await _new_feature(client, scope, actor)
    resp = await _create(client, scope, actor, _upload(f"# qa-hub: {feat['code']}\n" + FILE))
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "import_already_in_hub" and detail["feature_id"] == feat["id"]
    assert await _count_features(scope) == 1


async def test_upload_rules(client, scope, actor):
    assert (await _preview(client, scope, actor, _upload(filename="x.txt"))).status_code == 422
    big = _upload("a" * 1_048_577)
    assert (await _preview(client, scope, actor, big)).status_code == 422
    missing = {"source": "upload", "filename": "a.feature"}
    assert (await _preview(client, scope, actor, missing)).status_code == 422
    assert (await _preview(client, scope, actor, {"source": "git"})).status_code == 422


async def test_create_twice_from_the_same_git_link_is_refused(client, scope, actor, git):
    first = await _create(client, scope, actor, {"source": "git", "url": URL})
    assert first.status_code == 201, first.text
    second = await _create(client, scope, actor, {"source": "git", "url": URL})
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "path_in_use"
    assert await _count_features(scope) == 1


async def test_create_refuses_a_path_owned_by_another_feature(client, scope, actor):
    from sqlalchemy import update

    other = await _new_feature(client, scope, actor, title="Altra")
    async with TestSession() as s:
        await s.execute(
            update(TlFeature)
            .where(TlFeature.id == uuid.UUID(other["id"]))
            .values(git_path="src/pub/a.feature", import_source={"path": "src/imp/b.feature"})
        )
        await s.commit()
    for path in ("src/pub/a.feature",):
        resp = await _create(client, scope, actor, _upload(), target_path=path)
        assert resp.status_code == 409 and resp.json()["detail"]["code"] == "path_in_use"
    async with TestSession() as s:
        await s.execute(
            update(TlFeature).where(TlFeature.id == uuid.UUID(other["id"])).values(git_path=None)
        )
        await s.commit()
    resp = await _create(client, scope, actor, _upload(), target_path="src/imp/b.feature")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "path_in_use"
