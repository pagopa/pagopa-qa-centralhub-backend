from __future__ import annotations

# ruff: noqa: S101, F811
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_metrics import RevisionResultEnum as Outcome
from app.services import test_metrics as svc
from tests.test_nrt_ticket_status import Seed, db, seed  # noqa: F401  (fixtures reused)

URL = "/api/v1/test-metrics/nrts"


async def _ids(db: AsyncSession, seed: Seed, **filters: object) -> tuple[set[object], int]:
    runs, total = await svc.get_nrts(db, seed.test_object, None, 1, 50, **filters)
    return {run.test_run.id for run in runs}, total


async def test_outcome_filter_returns_only_that_outcome(db: AsyncSession, seed: Seed) -> None:
    ok = await seed.run(revision_result=Outcome.OK)
    await seed.run(revision_result=Outcome.KO)
    await seed.run()

    ids, total = await _ids(db, seed, revision_result=Outcome.OK)

    assert ids == {ok.id}
    assert total == 1


async def test_ticket_status_matches_either_ticket_case_insensitively(
    db: AsyncSession, seed: Seed
) -> None:
    product_only = await seed.run(product="PQ-1", product_status="Done")
    qa_only = await seed.run(qa="PQ-2", qa_status="Done")
    both = await seed.run(product="PQ-3", product_status="Backlog", qa="PQ-4", qa_status="done")
    await seed.run(product="PQ-5", product_status="Backlog")
    await seed.run()

    ids, total = await _ids(db, seed, ticket_status="DONE")

    assert ids == {product_only.id, qa_only.id, both.id}
    assert total == 3


async def test_with_tickets_returns_runs_linked_to_at_least_one_ticket(
    db: AsyncSession, seed: Seed
) -> None:
    product_only = await seed.run(product="PQ-1")
    qa_only = await seed.run(qa="PQ-2", qa_status="Done")
    both = await seed.run(product="PQ-3", product_status="Backlog", qa="PQ-4")
    await seed.run()
    await seed.run(product="", qa="   ")

    ids, total = await _ids(db, seed, with_tickets=True)

    assert ids == {product_only.id, qa_only.id, both.id}
    assert total == 3


async def test_with_tickets_false_does_not_filter(db: AsyncSession, seed: Seed) -> None:
    linked = await seed.run(product="PQ-1")
    unlinked = await seed.run()

    ids, total = await _ids(db, seed, with_tickets=False)

    assert ids == {linked.id, unlinked.id}
    assert total == 2


async def test_with_tickets_combines_with_the_ticket_status(db: AsyncSession, seed: Seed) -> None:
    done = await seed.run(product="PQ-1", product_status="Done")
    await seed.run(product="PQ-2", product_status="Backlog")

    ids, _ = await _ids(db, seed, with_tickets=True, ticket_status="Done")

    assert ids == {done.id}


async def test_filters_combine_and_pagination_total_follows_them(
    db: AsyncSession, seed: Seed
) -> None:
    keep = [
        await seed.run(product="PQ-1", product_status="Done", revision_result=Outcome.OK)
        for _ in range(3)
    ]
    await seed.run(product="PQ-2", product_status="Done", revision_result=Outcome.KO)
    await seed.run(product="PQ-3", product_status="Backlog", revision_result=Outcome.OK)

    runs, total = await svc.get_nrts(
        db, seed.test_object, None, 1, 2, revision_result=Outcome.OK, ticket_status="Done"
    )

    assert total == 3
    assert len(runs) == 2
    assert {run.test_run.id for run in runs} <= {run.id for run in keep}


async def test_endpoint_passes_the_filters_to_the_service(client: AsyncClient) -> None:
    mock = AsyncMock(return_value=([], 0))
    with patch.object(svc, "get_nrts", mock):
        await client.get(URL, params={"revision_result": "KO", "ticket_status": "Done"})
    assert mock.await_args.kwargs["revision_result"] == Outcome.KO
    assert mock.await_args.kwargs["ticket_status"] == "Done"
    assert mock.await_args.kwargs["with_tickets"] is False


async def test_endpoint_passes_with_tickets(client: AsyncClient) -> None:
    mock = AsyncMock(return_value=([], 0))
    with patch.object(svc, "get_nrts", mock):
        await client.get(URL, params={"with_tickets": "true"})
    assert mock.await_args.kwargs["with_tickets"] is True


async def test_endpoint_rejects_an_unknown_outcome(client: AsyncClient) -> None:
    response = await client.get(URL, params={"revision_result": "MAYBE"})
    assert response.status_code == 422


@pytest.mark.parametrize("params", [{}, {"revision_result": "OK"}])
async def test_endpoint_without_filters_passes_none(
    client: AsyncClient, params: dict[str, str]
) -> None:
    mock = AsyncMock(return_value=([], 0))
    with patch.object(svc, "get_nrts", mock):
        await client.get(URL, params=params)
    assert mock.await_args.kwargs["ticket_status"] is None
