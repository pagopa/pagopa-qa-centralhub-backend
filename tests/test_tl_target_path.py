# ruff: noqa: S101, F811
"""Create from file, Task 2: the repository path chosen for a feature (`target_path`)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import update

from app.config import settings
from app.models.test_lifecycle import TlFeature, TlFeatureRevision, TlScope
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
    assert resp.status_code == 200 and resp.json() == {"exists_on_base": True}
    resp = await client.get(
        f"{BASE}/features/{feat['id']}/path-check", params={"path": "src/x/missing.feature"}
    )
    assert resp.json() == {"exists_on_base": False}


async def test_path_check_without_git_is_false(client, scope, actor):
    feat = await _new_feature(client, scope, actor)
    resp = await client.get(
        f"{BASE}/features/{feat['id']}/path-check", params={"path": "src/x/a.feature"}
    )
    assert resp.status_code == 200 and resp.json() == {"exists_on_base": False}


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
    assert resp.json() == {"exists_on_base": False}
