from __future__ import annotations

# ruff: noqa: S101
import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, text, update

from app.config import settings
from app.models.status_page import (
    SpApplication,
    SpDeployEvent,
    SpProduct,
    SpSyncStatus,
    SpVersionState,
)
from app.services import status_page_sync as sync_svc
from app.services.status_page_refresh import (
    RefreshNotFoundError,
    refresh_application,
    refresh_product,
)
from app.services.status_page_sources import Reading
from app.services.status_page_sync import SYNC_LOCK_ID, StatusPageSyncInProgressError
from tests._db import TestSession, test_engine

USER = "dev@example.com"


@pytest.fixture(autouse=True)
def _github_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "github_token", "test-token")


@pytest_asyncio.fixture
async def product() -> AsyncIterator[tuple[SpProduct, list[SpApplication]]]:
    """A visible product with three applications; the third one is hidden."""
    suffix = uuid.uuid4().hex[:8]
    async with TestSession() as db:
        prod = SpProduct(name=f"zz-refresh-{suffix}", area="CORE")
        db.add(prod)
        await db.flush()
        apps = [
            SpApplication(
                product_id=prod.id,
                name=f"zz-refresh-{i}-{suffix}",
                product_key=f"zz-refresh-key-{i}-{suffix}",
                repository=f"zz-refresh-repo-{i}",
                runtime="AKS",
                ci="GHA",
                kind="backend",
                hidden=i == 2,
            )
            for i in range(3)
        ]
        db.add_all(apps)
        await db.commit()
    try:
        yield prod, apps
    finally:
        async with TestSession() as db:
            ids = [a.id for a in apps]
            await db.execute(delete(SpDeployEvent).where(SpDeployEvent.application_id.in_(ids)))
            await db.execute(delete(SpVersionState).where(SpVersionState.application_id.in_(ids)))
            await db.execute(delete(SpApplication).where(SpApplication.id.in_(ids)))
            await db.execute(delete(SpProduct).where(SpProduct.id == prod.id))
            await db.commit()


def _sources(version: str = "1.0.0", *, fail_uat: bool = False, delay: float = 0.0) -> Any:
    async def fake_repo(client: Any, repository: str) -> Reading:
        await asyncio.sleep(delay)
        return Reading("REPO", "OK", version, None)

    async def fake_env(client: Any, target: str, product_key: str) -> Reading:
        if fail_uat and target == "UAT":
            return Reading("UAT", "ERROR", None, "boom")
        return Reading(target, "OK", version, None)

    return (
        patch.object(sync_svc, "read_repo", AsyncMock(side_effect=fake_repo)),
        patch.object(sync_svc, "read_env", AsyncMock(side_effect=fake_env)),
    )


async def _age_repo_read(app_id: uuid.UUID, seconds: int) -> None:
    async with TestSession() as db:
        await db.execute(
            update(SpVersionState)
            .where(SpVersionState.application_id == app_id, SpVersionState.target == "REPO")
            .values(checked_at=datetime.now(UTC) - timedelta(seconds=seconds))
        )
        await db.commit()


@pytest.mark.asyncio
async def test_refresh_application_reads_and_returns_the_row(product: Any) -> None:
    _, apps = product
    p1, p2 = _sources()
    with p1, p2:
        async with TestSession() as db:
            result = await refresh_application(db, apps[0].id, requested_by=USER)
    assert result.read == 1 and result.skipped == 0
    assert [r.id for r in result.rows] == [apps[0].id]
    assert result.rows[0].envs["UAT"] is not None
    assert result.rows[0].envs["UAT"].version == "1.0.0"
    assert result.events == 4  # baselines for REPO, DEV, UAT, PROD


@pytest.mark.asyncio
async def test_refresh_within_cooldown_does_not_read(product: Any) -> None:
    _, apps = product
    p1, p2 = _sources()
    with p1 as repo, p2:
        async with TestSession() as db:
            await refresh_application(db, apps[0].id, requested_by=USER)
        async with TestSession() as db:
            result = await refresh_application(db, apps[0].id, requested_by=USER)
        assert repo.await_count == 1
    assert result.read == 0 and result.skipped == 1 and result.events == 0
    assert result.rows[0].envs["DEV"] is not None
    assert result.rows[0].envs["DEV"].version == "1.0.0"


@pytest.mark.asyncio
async def test_refresh_after_cooldown_reads_again(product: Any) -> None:
    _, apps = product
    p1, p2 = _sources()
    with p1, p2:
        async with TestSession() as db:
            await refresh_application(db, apps[0].id, requested_by=USER)
    await _age_repo_read(apps[0].id, 31)
    p1, p2 = _sources("1.1.0")
    with p1, p2:
        async with TestSession() as db:
            result = await refresh_application(db, apps[0].id, requested_by=USER)
    assert result.read == 1 and result.events == 4
    assert result.rows[0].repo is not None and result.rows[0].repo.version == "1.1.0"


@pytest.mark.asyncio
async def test_refresh_during_full_sync_is_refused(product: Any) -> None:
    _, apps = product
    p1, p2 = _sources()
    async with test_engine.connect() as other:
        await other.scalar(select(func.pg_advisory_lock(SYNC_LOCK_ID)))
        try:
            with p1 as repo, p2:
                async with TestSession() as db:
                    with pytest.raises(StatusPageSyncInProgressError):
                        await refresh_application(db, apps[0].id, requested_by=USER)
                repo.assert_not_called()
        finally:
            await other.execute(text("SELECT pg_advisory_unlock(:i)"), {"i": SYNC_LOCK_ID})
            await other.commit()
    async with TestSession() as db:
        count = await db.scalar(
            select(func.count())
            .select_from(SpVersionState)
            .where(SpVersionState.application_id == apps[0].id)
        )
    assert count == 0


@pytest.mark.asyncio
async def test_concurrent_refresh_of_same_application_reads_once(product: Any) -> None:
    _, apps = product
    p1, p2 = _sources(delay=0.5)

    async def one() -> Any:
        async with TestSession() as db:
            return await refresh_application(db, apps[0].id, requested_by=USER)

    with p1 as repo, p2:
        first, second = await asyncio.gather(one(), one())
        assert repo.await_count == 1
    assert sorted([first.read, second.read]) == [0, 1]
    assert len(first.rows) == 1 and len(second.rows) == 1


@pytest.mark.asyncio
async def test_refresh_manual_application_reads_repo_only(product: Any) -> None:
    _, apps = product
    async with TestSession() as db:
        await db.execute(
            update(SpApplication)
            .where(SpApplication.id == apps[0].id)
            .values(version_source="MANUAL")
        )
        db.add(
            SpVersionState(
                application_id=apps[0].id,
                target="UAT",
                version="9.9.9",
                read_status="MANUAL",
                checked_at=datetime.now(UTC),
            )
        )
        await db.commit()
    p1, p2 = _sources()
    with p1, p2 as env:
        async with TestSession() as db:
            result = await refresh_application(db, apps[0].id, requested_by=USER)
        env.assert_not_called()
    uat = result.rows[0].envs["UAT"]
    assert uat is not None and uat.version == "9.9.9" and uat.read_status == "MANUAL"


@pytest.mark.asyncio
async def test_refresh_keeps_failed_cell(product: Any) -> None:
    _, apps = product
    p1, p2 = _sources(fail_uat=True)
    with p1, p2:
        async with TestSession() as db:
            result = await refresh_application(db, apps[0].id, requested_by=USER)
    row = result.rows[0]
    assert row.envs["UAT"] is not None and row.envs["UAT"].read_status == "ERROR"
    assert row.envs["DEV"] is not None and row.envs["DEV"].version == "1.0.0"


@pytest.mark.asyncio
async def test_refresh_product_skips_hidden_and_cooled(product: Any) -> None:
    prod, apps = product
    p1, p2 = _sources()
    with p1, p2:
        async with TestSession() as db:
            await refresh_application(db, apps[1].id, requested_by=USER)
    await _age_repo_read(apps[1].id, 10)
    p1, p2 = _sources()
    with p1, p2:
        async with TestSession() as db:
            result = await refresh_product(db, prod.id, requested_by=USER)
    assert result.read == 1 and result.skipped == 1
    assert {r.id for r in result.rows} == {apps[0].id, apps[1].id}


@pytest.mark.asyncio
async def test_refresh_unknown_or_hidden_application_not_found(product: Any) -> None:
    _, apps = product
    async with TestSession() as db:
        with pytest.raises(RefreshNotFoundError):
            await refresh_application(db, uuid.uuid4(), requested_by=USER)
        with pytest.raises(RefreshNotFoundError):
            await refresh_application(db, apps[2].id, requested_by=USER)
        with pytest.raises(RefreshNotFoundError):
            await refresh_product(db, uuid.uuid4(), requested_by=USER)


@pytest.mark.asyncio
async def test_refresh_hidden_product_returns_no_rows(product: Any) -> None:
    prod, _ = product
    async with TestSession() as db:
        await db.execute(update(SpProduct).where(SpProduct.id == prod.id).values(hidden=True))
        await db.commit()
    p1, p2 = _sources()
    with p1 as repo, p2:
        async with TestSession() as db:
            result = await refresh_product(db, prod.id, requested_by=USER)
        repo.assert_not_called()
    assert result.rows == [] and result.read == 0


@pytest.mark.asyncio
async def test_refresh_does_not_touch_sync_status(product: Any) -> None:
    _, apps = product
    async with TestSession() as db:
        before = await db.get(SpSyncStatus, 1)
        snapshot = None if before is None else (before.status, before.finished_at)
    p1, p2 = _sources()
    with p1, p2:
        async with TestSession() as db:
            await refresh_application(db, apps[0].id, requested_by=USER)
    async with TestSession() as db:
        after = await db.get(SpSyncStatus, 1)
        assert (None if after is None else (after.status, after.finished_at)) == snapshot


@pytest.mark.asyncio
async def test_refresh_holds_the_sync_lock_on_its_own_session(product: Any) -> None:
    """The shared sync lock lives on the session connection: one pooled connection per refresh."""
    _, apps = product
    p1, p2 = _sources(delay=1.0)

    async def one() -> Any:
        async with TestSession() as db:
            return await refresh_application(db, apps[0].id, requested_by=USER)

    with p1, p2:
        task = asyncio.create_task(one())
        await asyncio.sleep(0.5)
        async with test_engine.connect() as other:
            advisory = set(
                await other.scalars(
                    text(
                        "SELECT pid FROM pg_locks WHERE locktype = 'advisory' "
                        "AND objid = :i AND mode = 'ShareLock'"
                    ),
                    {"i": SYNC_LOCK_ID},
                )
            )
            on_table = set(
                await other.scalars(
                    text(
                        "SELECT pid FROM pg_locks WHERE locktype = 'relation' "
                        "AND relation = 'sp_applications'::regclass"
                    )
                )
            )
        await task
    assert len(advisory) == 1
    assert advisory <= on_table
