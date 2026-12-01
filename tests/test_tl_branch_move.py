# ruff: noqa: S101, F811
"""Create from file, Task 4: a new repository path moves the file on the working branch."""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select

from app.models.audit_log import AuditLog
from app.models.test_lifecycle import TlFeatureRevision
from app.services.test_lifecycle import branch_sync
from app.services.test_lifecycle.actors import resolve_actor
from tests._db import TestSession
from tests.test_tl_feature_import import _create
from tests.test_tl_features import (  # noqa: F401  (fixture riusate)
    BASE,
    _use_test_db,
    actor,
    scope,
)
from tests.test_tl_import_git import PATH, URL, git  # noqa: F401

NEW = "src/integration/fdr3/feature/NEW.feature"


async def _created_from_git(client, scope, actor):
    resp = await _create(client, scope, actor, {"source": "git", "url": URL})
    assert resp.status_code == 201, resp.text
    return resp.json()["feature"]


async def _move(client, feat, actor, path=NEW):
    resp = await client.patch(
        f"{BASE}/features/{feat['id']}", json={"target_path": path, "actor_email": actor["email"]}
    )
    assert resp.status_code == 200, resp.text


async def _push(feat, actor, git):
    async with TestSession() as s:
        user = await resolve_actor(s, actor["email"])
        rev_id = uuid.UUID(feat["working_revision"]["id"])
        await branch_sync.push(s, uuid.UUID(feat["id"]), rev_id, user, git)


async def _status(feat, git):
    async with TestSession() as s:
        rev_id = uuid.UUID(feat["working_revision"]["id"])
        return await branch_sync.get_status(s, uuid.UUID(feat["id"]), rev_id, git)


async def _work_path(feat):
    async with TestSession() as s:
        rev = await s.get(TlFeatureRevision, uuid.UUID(feat["working_revision"]["id"]))
        return rev.work_path


def _branch_files(git, feat):
    return git.commits[git.branches[feat["working_revision"]["work_branch"]]]


async def test_opening_the_branch_records_the_path(client, scope, actor, git):
    feat = await _created_from_git(client, scope, actor)
    assert await _work_path(feat) == PATH


async def test_push_after_path_change_moves_the_file(client, scope, actor, git):
    feat = await _created_from_git(client, scope, actor)
    await _move(client, feat, actor)
    await _push(feat, actor, git)
    files = _branch_files(git, feat)
    assert NEW in files and PATH not in files
    assert await _work_path(feat) == NEW
    async with TestSession() as s:
        payloads = (
            await s.execute(
                select(AuditLog.detail).where(
                    AuditLog.resource_id == feat["id"], AuditLog.action == "tl.git.pushed"
                )
            )
        ).scalars().all()
    assert any(json.loads(p or "{}").get("moved_from") == PATH for p in payloads)


async def test_status_after_path_change_is_hub_unsynced_not_repo_changed(
    client, scope, actor, git
):
    feat = await _created_from_git(client, scope, actor)
    await _move(client, feat, actor)
    status = await _status(feat, git)
    assert status.hub_unsynced is True and status.repo_changed is False


async def test_push_when_old_file_already_gone(client, scope, actor, git):
    feat = await _created_from_git(client, scope, actor)
    git.remove_file(PATH, branch=feat["working_revision"]["work_branch"])
    await _move(client, feat, actor)
    await _push(feat, actor, git)
    files = _branch_files(git, feat)
    assert NEW in files and PATH not in files


async def test_path_change_refused_outside_draft(client, scope, actor, git):
    feat = await _created_from_git(client, scope, actor)
    async with TestSession() as s:
        rev = await s.get(TlFeatureRevision, uuid.UUID(feat["working_revision"]["id"]))
        from app.models.test_lifecycle import TlRevisionStatus

        rev.status = TlRevisionStatus.IN_REVIEW
        await s.commit()
    resp = await client.patch(
        f"{BASE}/features/{feat['id']}", json={"target_path": NEW, "actor_email": actor["email"]}
    )
    assert resp.status_code == 409


async def test_push_keeps_an_edited_old_file_unless_overwrite(client, scope, actor, git):
    import pytest

    feat = await _created_from_git(client, scope, actor)
    branch = feat["working_revision"]["work_branch"]
    git.seed_file(PATH, "# edited by a developer\n", branch=branch)
    await _move(client, feat, actor)
    with pytest.raises(branch_sync.RepoChangedError):
        await _push(feat, actor, git)
    assert PATH in _branch_files(git, feat) and NEW not in _branch_files(git, feat)


MAIN_URL = URL.replace("/blob/PQ-827-fdr-e2e-test-design/", "/blob/main/")


async def test_create_from_main_with_a_new_path_removes_the_original(client, scope, actor, git):
    from tests.test_tl_import_git import FILE

    git.seed_file(PATH, FILE)  # the file is on main
    resp = await _create(
        client, scope, actor, {"source": "git", "url": MAIN_URL}, target_path=NEW
    )
    assert resp.status_code == 201, resp.text
    feat = resp.json()["feature"]
    files = _branch_files(git, feat)
    assert NEW in files and PATH not in files


async def test_publish_an_upload_over_an_existing_main_file(client, scope, actor, git):
    from app.models.test_lifecycle import TlRevisionStatus
    from app.services.test_lifecycle import git_publish
    from tests.test_tl_feature_import import _upload

    git.seed_file(NEW, "# not managed by the hub\nFunzionalità: altro\n")
    resp = await _create(client, scope, actor, _upload(), target_path=NEW)
    assert resp.status_code == 201, resp.text
    feat = resp.json()["feature"]
    rev_id = uuid.UUID(feat["working_revision"]["id"])
    async with TestSession() as s:
        rev = await s.get(TlFeatureRevision, rev_id)
        rev.status = TlRevisionStatus.APPROVED
        await s.commit()
    async with TestSession() as s:
        user = await resolve_actor(s, actor["email"])
        await git_publish.publish_revision(s, uuid.UUID(feat["id"]), rev_id, user, git)
    async with TestSession() as s:
        rev = await s.get(TlFeatureRevision, rev_id)
        branch = rev.pr_branch
    text = git.commits[git.branches[branch]][NEW][0]
    assert text.startswith(f"# qa-hub: {feat['code']}")


async def test_push_onto_an_occupied_path_keeps_the_old_file(client, scope, actor, git):
    feat = await _created_from_git(client, scope, actor)
    branch = feat["working_revision"]["work_branch"]
    git.seed_file(NEW, "# someone else's file\n", branch=branch)
    await _move(client, feat, actor)
    with pytest.raises(branch_sync.RepoChangedError):
        await _push(feat, actor, git)
    assert PATH in _branch_files(git, feat)  # nothing removed before the conflict
