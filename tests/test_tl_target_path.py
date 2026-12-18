# ruff: noqa: S101, F811
"""Create from file, Task 2: the repository path chosen for a feature (`target_path`)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import update

from app.config import settings
from app.models.test_lifecycle import TlFeature, TlFeatureRevision, TlScope
from app.services.test_lifecycle import repo_path
from app.services.test_lifecycle.git_publish import revision_file_path
from tests._db import TestSession
from tests.test_tl_features import (  # noqa: F401  (fixture riusate)
    BASE,
    _new_feature,
    _use_test_db,
    actor,
    scope,
)
from tests.tl_fakes import FakeGitClient, install_fake_git


def test_revision_file_path_precedence():
    sc = TlScope(code="FdR3", name="x", repo_folder="src/fdr3")
    rev = TlFeatureRevision(title="Recupero FdR", number=1)
    feat = TlFeature(code="FdR3_001", number=1)
    assert revision_file_path(sc, feat, rev) == "src/fdr3/FdR3_001_Recupero_FdR.feature"
    feat.import_source = {"path": "src/imported/a.feature"}
    assert revision_file_path(sc, feat, rev) == "src/imported/a.feature"
    feat.target_path = "src/chosen/b.feature"
    assert revision_file_path(sc, feat, rev) == "src/chosen/b.feature"
    feat.git_path = "src/published/c.feature"
    assert revision_file_path(sc, feat, rev) == "src/published/c.feature"


async def _patch(client, feat, actor, path):
    return await client.patch(
        f"{BASE}/features/{feat['id']}", json={"target_path": path, "actor_email": actor["email"]}
    )


async def test_patch_sets_and_clears_target_path(client, scope, actor):
    feat = await _new_feature(client, scope, actor, title="Pagamento")
    generated = feat["file_path"]
    assert generated == f"features/ambito/{feat['code']}_Pagamento.feature"
    assert feat["target_path"] is None
    resp = await _patch(client, feat, actor, " src/x/a.feature ")
    assert resp.status_code == 200, resp.text
    assert resp.json()["target_path"] == "src/x/a.feature"
    assert resp.json()["file_path"] == "src/x/a.feature"
    resp = await _patch(client, feat, actor, None)
    assert resp.status_code == 200
    assert resp.json()["target_path"] is None and resp.json()["file_path"] == generated


@pytest.mark.parametrize(
    "path",
    ["../a.feature", "a.txt", "/abs/a.feature", "a//b.feature", "a?.feature", "a/./b.feature"],
)
async def test_patch_rejects_bad_paths(client, scope, actor, path):
    feat = await _new_feature(client, scope, actor)
    resp = await _patch(client, feat, actor, path)
    assert resp.status_code == 422, resp.text


async def test_patch_rejects_a_path_used_by_another_feature(client, scope, actor):
    first = await _new_feature(client, scope, actor, title="Uno")
    second = await _new_feature(client, scope, actor, title="Due")
    assert (await _patch(client, first, actor, "src/x/a.feature")).status_code == 200
    resp = await _patch(client, second, actor, "src/x/a.feature")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "path_in_use"
    assert first["code"] in resp.json()["detail"]["message"]
    async with TestSession() as s:
        await s.execute(
            update(TlFeature)
            .where(TlFeature.id == uuid.UUID(first["id"]))
            .values(target_path=None, import_source={"path": "src/x/imp.feature"})
        )
        await s.commit()
    resp = await _patch(client, second, actor, "src/x/imp.feature")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "path_in_use"


async def test_patch_refused_once_published(client, scope, actor):
    feat = await _new_feature(client, scope, actor)
    async with TestSession() as s:
        await s.execute(
            update(TlFeature)
            .where(TlFeature.id == uuid.UUID(feat["id"]))
            .values(git_path="features/ambito/published.feature")
        )
        await s.commit()
    resp = await _patch(client, feat, actor, "src/x/a.feature")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "path_locked"


async def test_path_check_reports_existing_file(client, scope, actor, monkeypatch):
    monkeypatch.setattr(settings, "tl_repo", "pagopa/pagopa-platform-integration-test")
    fake = install_fake_git(monkeypatch, FakeGitClient())
    fake.seed_file("src/x/exists.feature", "Funzionalità: x\n")
    feat = await _new_feature(client, scope, actor)
    resp = await client.get(
        f"{BASE}/features/{feat['id']}/path-check", params={"path": "src/x/exists.feature"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"exists_on_base": True, "outside_scope": True}
    resp = await client.get(
        f"{BASE}/features/{feat['id']}/path-check", params={"path": "src/x/missing.feature"}
    )
    assert resp.json() == {"exists_on_base": False, "outside_scope": True}


async def test_path_check_without_git_is_false(client, scope, actor):
    feat = await _new_feature(client, scope, actor)
    resp = await client.get(
        f"{BASE}/features/{feat['id']}/path-check", params={"path": "src/x/a.feature"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"exists_on_base": False, "outside_scope": True}


async def test_an_imported_path_left_for_another_is_free(client, scope, actor):
    moved = await _new_feature(client, scope, actor, title="Spostata")
    async with TestSession() as s:
        await s.execute(
            update(TlFeature)
            .where(TlFeature.id == uuid.UUID(moved["id"]))
            .values(import_source={"path": "src/old/a.feature"}, target_path="src/new/a.feature")
        )
        await s.commit()
    other = await _new_feature(client, scope, actor, title="Altra")
    resp = await _patch(client, other, actor, "src/old/a.feature")
    assert resp.status_code == 200, resp.text


async def test_path_check_ignores_the_features_own_file(client, scope, actor, monkeypatch):
    monkeypatch.setattr(settings, "tl_repo", "pagopa/pagopa-platform-integration-test")
    fake = install_fake_git(monkeypatch, FakeGitClient())
    fake.seed_file("src/x/own.feature", "Funzionalità: x\n")
    feat = await _new_feature(client, scope, actor)
    async with TestSession() as s:
        await s.execute(
            update(TlFeature)
            .where(TlFeature.id == uuid.UUID(feat["id"]))
            .values(import_source={"branch": "main", "path": "src/x/own.feature"})
        )
        await s.commit()
    resp = await client.get(
        f"{BASE}/features/{feat['id']}/path-check", params={"path": "src/x/own.feature"}
    )
    assert resp.json()["exists_on_base"] is False


async def test_path_check_tells_a_path_outside_the_scope_root(client, scope, actor):
    """The scope fixture's root is `features/ambito`: subfolders are inside, siblings are not."""
    feat = await _new_feature(client, scope, actor)
    url = f"{BASE}/features/{feat['id']}/path-check"
    deep = await client.get(url, params={"path": "features/ambito/sub/a/x.feature"})
    assert deep.json()["outside_scope"] is False
    sibling = await client.get(url, params={"path": "features/ambito2/x.feature"})
    assert sibling.json()["outside_scope"] is True


def test_subfolders_of_a_root():
    tree = [
        "src/wisp/features/a/x.feature",
        "src/wisp/features/a/b/y.feature",
        "src/wisp/features/top.feature",
        "src/wisp/features/c/readme.md",
        "src/wisp/featuresX/z.feature",
        "src/other/w.feature",
    ]
    assert repo_path.subfolders(tree, "src/wisp/features/") == ["", "a", "a/b"]
    assert repo_path.subfolders(tree, None) == []
    assert repo_path.inside_root("src/wisp/features/a/x.feature", "src/wisp/features")
    assert not repo_path.inside_root("src/wisp/featuresX/z.feature", "src/wisp/features")
    assert repo_path.inside_root("anything.feature", "")


async def test_scope_folders_endpoint(client, scope, monkeypatch):
    fake = install_fake_git(monkeypatch, FakeGitClient())
    fake.seed_file("features/ambito/nodoInviaRPT/a.feature", "Funzionalità: a\n")
    fake.seed_file("features/ambito/nodoInviaCarrelloRPT/b.feature", "Funzionalità: b\n")
    fake.seed_file("features/altro/c.feature", "Funzionalità: c\n")
    resp = await client.get(f"{BASE}/scopes/{scope['id']}/folders")
    assert resp.status_code == 200
    assert resp.json() == {
        "root": "features/ambito",
        "folders": ["", "nodoInviaCarrelloRPT", "nodoInviaRPT"],
        "available": True,
    }
    fake.fail_once("list_tree")
    down = (await client.get(f"{BASE}/scopes/{scope['id']}/folders")).json()
    assert down["available"] is False and down["folders"] == []
    missing = await client.get(f"{BASE}/scopes/{uuid.uuid4()}/folders")
    assert missing.status_code == 404
