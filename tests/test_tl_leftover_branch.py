# ruff: noqa: F811, S101
"""A working branch left by a feature that had the same code is not reused."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from app.models.test_lifecycle import TlFeatureRevision
from app.services.test_lifecycle.branch_sync_rules import default_branch_name
from tests._db import TestSession
from tests.test_tl_branch_sync import _push, _rev, _setup
from tests.test_tl_features import (  # noqa: F401  (fixture riusate)
    _use_test_db,
    actor,
    scope,
)
from tests.test_tl_git_publish import fake  # noqa: F401
from tests.test_tl_workflow import (  # noqa: F401
    _do,
    _ready_feature,
    reviewer,
)

OLD = datetime(2020, 1, 1, tzinfo=UTC)
OTHER = "features/other/FEAT_007_Other.feature"


def _leftover(fake, branch, *, when=OLD, text="old feature"):
    """`branch` from main with one commit on another feature file, made at `when`."""
    fake.branches[branch] = fake.branches["main"]
    if text is not None:
        fake.seed_file(OTHER, text, branch=branch)
    fake.commit_dates[fake.branches[branch]] = when
    return fake.branches[branch]


async def _set_branch(rid, branch):
    async with TestSession() as s:
        (await s.get(TlFeatureRevision, rid)).work_branch = branch
        await s.commit()


async def test_push_moves_off_a_leftover_branch(client, scope, actor, fake):
    fid, rid, feat = await _setup(client, scope, actor, branch=None)
    branch = default_branch_name(feat["code"], 1)
    await _set_branch(rid, branch)
    left_head = _leftover(fake, branch)

    out = await _push(fake, fid, rid, actor)

    assert out.branch == f"{branch}-2"
    assert (await _rev(rid)).work_branch == f"{branch}-2"
    assert OTHER not in fake.files(f"{branch}-2")
    assert fake.branches[branch] == left_head  # the leftover is never touched


async def test_publish_opens_the_pr_on_a_free_branch(client, scope, actor, reviewer, fake):
    detail = await _ready_feature(client, scope, actor, reviewer)
    branch = f"qa-hub/{detail['code']}-r1"
    _leftover(fake, branch)
    out = (await _do(client, detail, "submit", actor["email"])).json()
    done = (await _do(client, out, "approve", reviewer["email"])).json()

    rev = done["working_revision"]
    assert rev["pr_state"] == "open"
    assert fake.pulls[rev["pr_number"]].head_branch == f"{branch}-2"
    assert OTHER not in fake.files(f"{branch}-2")
    r = await _rev(uuid.UUID(rev["id"]))
    assert r.work_branch == r.pr_branch == f"{branch}-2"


async def test_branch_written_after_the_revision_is_kept(client, scope, actor, fake):
    fid, rid, feat = await _setup(client, scope, actor, branch=None)
    branch = default_branch_name(feat["code"], 1)
    await _set_branch(rid, branch)
    _leftover(fake, branch, when=datetime.now(UTC))  # e.g. a developer's step code

    out = await _push(fake, fid, rid, actor)

    assert out.branch == branch
    assert OTHER in fake.files(branch)


async def test_empty_old_branch_is_reused(client, scope, actor, fake):
    fid, rid, feat = await _setup(client, scope, actor, branch=None)
    branch = default_branch_name(feat["code"], 1)
    await _set_branch(rid, branch)
    _leftover(fake, branch, text=None)  # no commit of its own: nothing to leak

    assert (await _push(fake, fid, rid, actor)).branch == branch


async def test_branch_chosen_by_a_person_is_kept(client, scope, actor, fake):
    fid, rid, _ = await _setup(client, scope, actor, branch="feature/my-work")
    _leftover(fake, "feature/my-work")

    out = await _push(fake, fid, rid, actor)

    assert out.branch == "feature/my-work"
    assert OTHER in fake.files("feature/my-work")
