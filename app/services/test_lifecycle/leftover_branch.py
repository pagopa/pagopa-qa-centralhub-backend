"""Working branches left on the repository by a feature that no longer owns them.

The hub names a working branch after the feature code and the revision number
(`qa-hub/FEAT_005_GEC-r1`). Deleting a feature, or giving its code to another feature, leaves
the branch on the repository with the commits written for the old feature. A new revision that
gets the same name must not build on them: they would end up in its pull request.

A branch is a leftover of someone else when all of these hold:
- its name is one the hub generates for this revision (a name chosen by a person at "Riapri", or
  the shared branch of a migration, is used as it is);
- the revision has no pull request and no other revision refers to the branch;
- its last commit is older than the revision, so nothing on it was written for the revision;
- it differs from the base branch (an empty branch is harmless and is reused).

The leftover is never reset or deleted (it may hold someone's work): the revision moves to the
first free variant of the name (`qa-hub/FEAT_005_GEC-r1-2`).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.test_lifecycle import TlFeature, TlFeatureRevision
from app.services.test_lifecycle.branch_sync_rules import MAX_BRANCH_LEN, default_branch_name
from app.services.test_lifecycle.log_safe import log_safe

logger = logging.getLogger(__name__)

_MAX_VARIANTS = 20


async def _referenced(
    db: AsyncSession, branch: str, except_revision: uuid.UUID | None = None
) -> bool:
    """Some revision (other than `except_revision`) has `branch` as working or PR branch."""
    query = select(TlFeatureRevision.id).where(
        or_(TlFeatureRevision.work_branch == branch, TlFeatureRevision.pr_branch == branch)
    )
    if except_revision is not None:
        query = query.where(TlFeatureRevision.id != except_revision)
    found = (await db.execute(query.limit(1))).first() is not None
    await db.commit()  # ends the read: no transaction during the network, nothing expired
    return found


async def free_branch(
    db: AsyncSession, client: Any, feature_id: uuid.UUID, revision_id: uuid.UUID, branch: str
) -> str:
    """`branch`, or a free variant of it when `branch` is a leftover of another feature.

    Call it with no transaction open, before the branch is created or written. When it picks a
    variant it saves it as the revision's working branch (only if that was still `branch`) and
    commits. Git errors propagate, like those of the call that follows.
    """
    from app.services.test_lifecycle.git_publish import branch_name  # import cycle

    # fresh rows, not the caller's objects (expired by its commit)
    feature = await db.get(TlFeature, feature_id, populate_existing=True)
    rev = await db.get(TlFeatureRevision, revision_id, populate_existing=True)
    if feature is None or rev is None or rev.pr_number is not None:
        await db.commit()
        return branch
    hub_names = {default_branch_name(feature.code, rev.number), branch_name(feature, rev)}
    created_at = rev.created_at
    await db.commit()  # a rollback would expire the caller's objects
    if branch not in hub_names or await _referenced(db, branch, revision_id):
        return branch
    if not await client.branch_exists(branch):
        return branch
    head = await client.head_sha(branch)
    if await client.commit_date(head) >= created_at:
        return branch
    if not await client.compare(await client.head_sha(settings.tl_base_branch), head):
        return branch

    for n in range(2, _MAX_VARIANTS + 2):
        candidate = f"{branch}-{n}"
        if len(candidate) > MAX_BRANCH_LEN:
            break
        if await _referenced(db, candidate) or await client.branch_exists(candidate):
            continue
        rev = await db.get(
            TlFeatureRevision, revision_id, with_for_update=True, populate_existing=True
        )
        if rev is not None and rev.work_branch == branch:
            rev.work_branch = candidate
        await db.commit()
        logger.warning(
            "Branch %s left by another feature: revision %s uses %s",
            log_safe(branch),
            log_safe(revision_id),
            log_safe(candidate),
        )
        return candidate
    logger.warning("No free variant of the leftover branch %s", log_safe(branch))
    return branch
