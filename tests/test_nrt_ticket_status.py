from __future__ import annotations

# ruff: noqa: S101
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_metrics import EnvEnum, RevisionResultEnum, TriggerTypeEnum
from app.models.test_metrics import TestRun as RunModel
from app.models.test_metrics import TestSuite as SuiteModel
from app.services.nrt_ticket_status import normalize_issue_key, refresh_ticket_statuses
from tests._db import TestSession

KEY_RE = re.compile(r"[A-Z][A-Z0-9]+-\d+")


def _issue(key: str, status: str) -> dict[str, Any]:
    return {"key": key, "fields": {"status": {"name": status}}}


class FakeJira:
    """Answers only for the keys in `statuses`; records the keys of every JQL call."""

    def __init__(
        self,
        statuses: dict[str, str],
        *,
        bad_keys: set[str] | None = None,
        status_code: int = 400,
        on_call: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.statuses = statuses
        self.bad_keys = bad_keys or set()
        self.status_code = status_code
        self.on_call = on_call
        self.jql_calls: list[list[str]] = []

    async def get_issues_by_jql(self, jql: str) -> list[dict[str, Any]]:
        keys = KEY_RE.findall(jql)
        self.jql_calls.append(keys)
        if self.on_call:
            await self.on_call()
        if self.bad_keys & set(keys):
            request = httpx.Request("POST", "https://jira.test/search")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("bad", request=request, response=response)
        return [_issue(key, self.statuses[key]) for key in keys if key in self.statuses]


class Seed:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.test_object = f"tkt-{uuid.uuid4().hex[:8]}"
        self.project = "ZT" + uuid.uuid4().hex[:6].upper().replace("-", "")
        self._counter = 0
        self.suite: SuiteModel | None = None

    def key(self) -> str:
        self._counter += 1
        return f"{self.project}-{self._counter}"

    async def run(
        self,
        *,
        product: str | None = None,
        qa: str | None = None,
        product_status: str | None = None,
        qa_status: str | None = None,
        days_ago: float = 1,
        revision_result: RevisionResultEnum | None = None,
    ) -> RunModel:
        if self.suite is None:
            self.suite = SuiteModel(
                test_object=self.test_object, test_type="e2e", test_object_version="1.0.0"
            )
            self.db.add(self.suite)
            await self.db.flush()
        end = datetime.now(UTC) - timedelta(days=days_ago)
        run = RunModel(
            suite_id=self.suite.id,
            env=EnvEnum.UAT,
            trigger_type=TriggerTypeEnum.CRON,
            timestamp_start=end - timedelta(minutes=5),
            timestamp_end=end,
            test_origin="NRT",
            product_issue=product,
            qa_issue=qa,
            product_issue_status=product_status,
            qa_issue_status=qa_status,
            revision_result=revision_result,
        )
        self.db.add(run)
        await self.db.commit()
        return run

    async def reload(self, run: RunModel) -> RunModel:
        await self.db.refresh(run)
        return run


@pytest.fixture
async def db() -> AsyncIterator[AsyncSession]:
    async with TestSession() as session:
        yield session
        await session.rollback()


@pytest.fixture
async def seed(db: AsyncSession) -> AsyncIterator[Seed]:
    data = Seed(db)
    yield data
    await db.rollback()
    await db.execute(delete(SuiteModel).where(SuiteModel.test_object == data.test_object))
    await db.commit()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (" pq-825 ", "PQ-825"),
        ("PIDM-12", "PIDM-12"),
        ("hello", None),
        ("", None),
        (None, None),
        ("PQ-", None),
    ],
)
def test_normalize_issue_key(value: str | None, expected: str | None) -> None:
    assert normalize_issue_key(value) == expected


async def test_refreshes_product_and_qa_statuses(db: AsyncSession, seed: Seed) -> None:
    product, qa = seed.key(), seed.key()
    run = await seed.run(product=product, qa=qa, product_status="Backlog", qa_status="In Progress")
    jira = FakeJira({product: "Done", qa: "Done"})

    result = await refresh_ticket_statuses(db, jira)  # type: ignore[arg-type]

    fresh = await seed.reload(run)
    assert (fresh.product_issue_status, fresh.qa_issue_status) == ("Done", "Done")
    assert result["updated"] == 2
    assert result["checked"] >= 2


async def test_ignores_runs_out_of_window_and_without_tickets(db: AsyncSession, seed: Seed) -> None:
    old_key, in_key = seed.key(), seed.key()
    old = await seed.run(product=old_key, product_status="Backlog", days_ago=45)
    await seed.run()
    inside = await seed.run(product=in_key, product_status="Backlog")
    jira = FakeJira({old_key: "Done", in_key: "Done"})

    await refresh_ticket_statuses(db, jira)  # type: ignore[arg-type]

    assert (await seed.reload(old)).product_issue_status == "Backlog"
    assert (await seed.reload(inside)).product_issue_status == "Done"
    assert all(old_key not in call for call in jira.jql_calls)


async def test_unchanged_and_unknown_keys_are_not_written(db: AsyncSession, seed: Seed) -> None:
    same, missing = seed.key(), seed.key()
    run = await seed.run(product=same, qa=missing, product_status="Done", qa_status="In Review")
    jira = FakeJira({same: "Done"})

    result = await refresh_ticket_statuses(db, jira)  # type: ignore[arg-type]

    fresh = await seed.reload(run)
    assert (fresh.product_issue_status, fresh.qa_issue_status) == ("Done", "In Review")
    assert result["updated"] == 0


async def test_legacy_keys_are_normalised_and_free_text_not_sent(
    db: AsyncSession, seed: Seed
) -> None:
    key = seed.key()
    padded = await seed.run(product=f"  {key.lower()} ", product_status="Backlog")
    garbage = await seed.run(product="hello", product_status="Backlog")
    jira = FakeJira({key: "Done"})

    await refresh_ticket_statuses(db, jira)  # type: ignore[arg-type]

    assert (await seed.reload(padded)).product_issue_status == "Done"
    assert (await seed.reload(garbage)).product_issue_status == "Backlog"
    assert not any("hello" in str(call).lower() for call in jira.jql_calls)


async def test_keys_are_sent_in_chunks_of_at_most_50(db: AsyncSession, seed: Seed) -> None:
    keys = [seed.key() for _ in range(120)]
    for key in keys:
        await seed.run(product=key, product_status="Backlog")
    jira = FakeJira({key: "Done" for key in keys})

    await refresh_ticket_statuses(db, jira)  # type: ignore[arg-type]

    assert all(len(call) <= 50 for call in jira.jql_calls)
    assert set(keys) <= {key for call in jira.jql_calls for key in call}


async def test_bad_key_is_isolated_by_splitting_the_chunk(db: AsyncSession, seed: Seed) -> None:
    keys = [seed.key() for _ in range(6)]
    bad = keys[3]
    runs = [await seed.run(product=key, product_status="Backlog") for key in keys]
    jira = FakeJira({key: "Done" for key in keys if key != bad}, bad_keys={bad})

    await refresh_ticket_statuses(db, jira)  # type: ignore[arg-type]

    for key, run in zip(keys, runs, strict=True):
        expected = "Backlog" if key == bad else "Done"
        assert (await seed.reload(run)).product_issue_status == expected
    # splitting needs far fewer calls than one lookup per key
    assert len(jira.jql_calls) < 2 * len(keys)


async def test_other_jira_errors_abort_the_refresh(db: AsyncSession, seed: Seed) -> None:
    key = seed.key()
    run = await seed.run(product=key, product_status="Backlog")
    jira = FakeJira({key: "Done"}, bad_keys={key}, status_code=500)

    with pytest.raises(httpx.HTTPStatusError):
        await refresh_ticket_statuses(db, jira)  # type: ignore[arg-type]

    assert (await seed.reload(run)).product_issue_status == "Backlog"


async def test_a_ticket_changed_during_the_jira_call_is_not_overwritten(
    db: AsyncSession, seed: Seed
) -> None:
    old, new = seed.key(), seed.key()
    run = await seed.run(product=old, product_status="Backlog")
    run_id = run.id

    async def user_saves_another_ticket() -> None:
        async with TestSession() as other:
            await other.execute(
                update(RunModel)
                .where(RunModel.id == run_id)
                .values(product_issue=new, product_issue_status="In Progress")
            )
            await other.commit()

    jira = FakeJira({old: "Done"}, on_call=user_saves_another_ticket)

    result = await refresh_ticket_statuses(db, jira)  # type: ignore[arg-type]

    fresh = await seed.reload(run)
    assert (fresh.product_issue, fresh.product_issue_status) == (new, "In Progress")
    assert result["updated"] == 0
