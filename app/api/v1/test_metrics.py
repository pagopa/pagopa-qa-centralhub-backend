from __future__ import annotations

import logging
import uuid
from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel
from datetime import datetime, timezone

from app.config import settings
from app.deps import DbDep
from app.messaging.producers.quality_gate import emit_quality_gate_completed
from app.models.test_metrics import RevisionResultEnum, TestSuite, TestExecution, TestRun, FlakyScenario
from app.schemas.test_metrics import NrtDetailsObject, TestExecutionCreate, TestExecutionOut, FlakyScenarioIn, FlakyScenarioOut
from app.schemas.test_metrics import TestSuiteOut, TestSuiteCreate, TestRunCreate, TestRunOut, NrtListObject, UpdateNrtsObject, NrtWithLatestRunOut
from app.schemas.test_metrics import PendingRunsOut, TicketStatusRefreshOut
from app.schemas.quality_gate import QualityGateScenarioOut
from app.services import quality_gate as quality_gate_svc
from app.services import nrt_ticket_status as nrt_ticket_status_svc
from app.services import test_metrics as test_metrics_svc
from app.services.test_lifecycle import nrt as tl_nrt_svc
from app.schemas.common import PaginatedResponse
from app.services.jira import JiraClient


router = APIRouter()
logger = logging.getLogger(__name__)

@router.post("/test-suites", response_model=TestSuiteOut)
async def create_test_suite(
    body: TestSuiteCreate,
    db: DbDep,
) -> TestSuiteOut:
    if body is None or (body.test_type == "" or body.test_object == "" or body.test_object_version == ""):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Request body or one of its required fields (test_type, test_object and test_object_version) cannot be None",
        )
    model = TestSuite(**body.model_dump())

    try:
        test_suite = await test_metrics_svc.create_test_suite(db, model)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{str(e)}",
        )
    
    if test_suite is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create test suite",
        )
    return test_suite

@router.get("/test-suites/latest/", response_model=TestSuiteOut)
async def get_latest_test_suite_version(
    test_object: str,
    db: DbDep,
    test_object_version: str | None = None,
    test_type: str | None = None,
) -> TestSuiteOut:
    if not test_object:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query parameter 'test_object' cannot be empty",
        )
    if test_object_version == "" or test_type == "":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query parameters 'test_object_version' and 'test_type' cannot be empty when provided",
        )
    test_suite = await test_metrics_svc.get_latest_test_suite_version(
        db, test_object, test_object_version, test_type
    )
    if not test_suite:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No test suite found",
        )
    return test_suite

@router.post("/test-runs", response_model=TestRunOut)
async def create_test_run(
    body: TestRunCreate,
    db: DbDep,
    ) -> TestRunOut:
    if body is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Request body cannot be None",
        )
    model = TestRun(**body.model_dump())
    is_quality_gate = body.test_origin == "QG"
    try:
        # A Quality Gate run is committed together with its message (see the emitter below).
        test_run_out = await test_metrics_svc.create_test_run(db, model, commit=not is_quality_gate)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{str(e)}",
        )
    if test_run_out is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create test run",
        )
    if is_quality_gate:
        await emit_quality_gate_completed(db, test_run_out)
        await db.refresh(test_run_out)
    return TestRunOut.model_validate(test_run_out)

@router.post("/test-executions", response_model=list[TestExecutionOut])
async def create_test_execution(
    body: list[TestExecutionCreate],    
    db: DbDep,
    ) -> list[TestExecutionOut]:
    if body is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Request body cannot be None",
        )
    models = [TestExecution(**te.model_dump()) for te in body]

    try:
        test_executions_out = await test_metrics_svc.create_test_execution(db, models)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{str(e)}",
        )
    if test_executions_out is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create test execution",
        )
    out = [TestExecutionOut.model_validate(te) for te in test_executions_out]
    await _promote_running_best_effort(db, {te.run_id for te in out})
    return out


async def _promote_running_best_effort(db: DbDep, run_ids: set[uuid.UUID]) -> None:
    """Test Lifecycle: feature IMPLEMENTED -> RUNNING. Non fa mai fallire l'ingest."""
    if not run_ids:
        return
    try:
        await tl_nrt_svc.promote_running(db, run_ids=list(run_ids))
    except Exception:
        logger.exception("tl_nrt_promote_running_failed")
        try:
            await db.rollback()
        except Exception:
            logger.exception("tl_nrt_promote_running_rollback_failed")

@router.get("/nrts", response_model=PaginatedResponse[NrtListObject])
async def get_nrts(db: DbDep, test_object: Annotated[str| None, Query()] = None,
    origin: Annotated[str | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
    revision_result: Annotated[RevisionResultEnum | None, Query()] = None,
    ticket_status: Annotated[str | None, Query()] = None,
    with_tickets: Annotated[bool, Query()] = False,
    ):
    try:
        nrts, total = await test_metrics_svc.get_nrts(
            db,
            test_object,
            origin,
            page,
            page_size,
            revision_result=revision_result,
            ticket_status=ticket_status,
            with_tickets=with_tickets,
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{str(e)}",
        )
    if nrts is None or len(nrts) == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No NRTs found",
            )
    return PaginatedResponse(items=nrts, total=total, page=page, page_size=page_size)

@router.get("/nrt/{id}", response_model=list[TestExecutionOut])
async def get_nrt_by_id(db: DbDep, id: str ):
    try:
        nrt = await test_metrics_svc.get_nrt_by_id(db, id)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{str(e)}",
        )
    if nrt is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="NRT not found",
        )
    return nrt

@router.post("/nrts/ticket-status/refresh", response_model=TicketStatusRefreshOut)
async def refresh_ticket_status(db: DbDep) -> TicketStatusRefreshOut:
    """Align the stored Jira status of the tickets linked to the listed runs with Jira."""
    if not (settings.jira_base_url and settings.jira_email and settings.jira_api_token):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Jira not configured")
    try:
        result = await nrt_ticket_status_svc.refresh_ticket_statuses(db, JiraClient())
    except httpx.HTTPError as exc:
        logger.exception("nrt_ticket_status_refresh_failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Jira request failed"
        ) from exc
    return TicketStatusRefreshOut(**result)


@router.put("/nrts/update", response_model=UpdateNrtsObject)
async def update_nrt(
    body: UpdateNrtsObject,
    db: DbDep,
    ) -> UpdateNrtsObject:
    try:
        updated_nrt = await test_metrics_svc.update_nrt(db, body)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{str(e)}",
        )
    if updated_nrt is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="NRT not found",
        )
    return updated_nrt


@router.post("/flaky-scenarios/save", response_model=list[FlakyScenarioOut])
async def save_flaky_scenarios(
    db: DbDep,
    flaky_scenarios: list[FlakyScenarioIn],
) -> list[FlakyScenarioOut]:
    try:
        if flaky_scenarios is not None and len(flaky_scenarios) > 0:
            saved_or_updated_scenarios = await test_metrics_svc.save_or_update_flaky_scenarios(db, flaky_scenarios)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{str(e)}",
        )
    if saved_or_updated_scenarios is None or len(saved_or_updated_scenarios) == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No flaky scenarios saved or updated",
        )
    return saved_or_updated_scenarios


@router.get("/flaky-scenarios", response_model=list[FlakyScenarioOut])
async def get_flaky_scenarios(
    db: DbDep,
    test_object: Annotated[str | None, Query()] = None,
) -> list[FlakyScenarioOut]:
    try:
        scenarios = await test_metrics_svc.get_flaky_scenarios(db, test_object)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{str(e)}",
        )
    if scenarios is None or len(scenarios) == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No flaky scenarios found",
        )
    return scenarios

@router.get("/nrts-suites", response_model=list[NrtWithLatestRunOut])
async def list_suites(db: DbDep,
    origin: Annotated[str | None, Query()] = None) -> list[NrtWithLatestRunOut]:
    pairs = await test_metrics_svc.list_suites_with_latest_run(db, origin)
    return [
        NrtWithLatestRunOut(suite=suite, latest_run=run, trend=trend)
        for suite, run, trend in pairs
    ]


@router.get("/pending-runs", response_model=PendingRunsOut)
async def pending_runs(db: DbDep) -> PendingRunsOut:
    return await test_metrics_svc.get_pending_runs(db)


@router.get("/avg-pass-rate", response_model=int)
async def avg_pass_rate(db: DbDep) -> int | None:
    avg_rate = await test_metrics_svc.get_avg_pass_rate(db)
    if avg_rate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No pass rate data found",
        )
    return avg_rate


# ── TAS and NRT run reports ────────────────────────────────────────
# The single-run report of a TAS or NRT run (linked from the EA map «Live» panel) is the
# same one the Quality Gate has: it reuses its service with the TAS origin, or with "NRT"
# (any origin other than TAS and QG, like the NRT list). 404 if the run does not exist,
# 403 if it is of another origin.


async def _run_report(db: DbDep, run_id: uuid.UUID, origin: str) -> NrtListObject:
    try:
        return await quality_gate_svc.get_quality_gate_run(db, run_id, origin=origin)
    except quality_gate_svc.QualityGateRunNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found") from exc
    except quality_gate_svc.NotAQualityGateRunError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=f"Not a {origin} run"
        ) from exc


async def _run_report_scenarios(
    db: DbDep, run_id: uuid.UUID, origin: str
) -> list[QualityGateScenarioOut]:
    try:
        scenarios = await quality_gate_svc.list_quality_gate_run_scenarios(
            db, run_id, origin=origin
        )
    except quality_gate_svc.QualityGateRunNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found") from exc
    except quality_gate_svc.NotAQualityGateRunError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=f"Not a {origin} run"
        ) from exc
    return [QualityGateScenarioOut.model_validate(s) for s in scenarios]


@router.get("/tas/test-runs/{run_id}", response_model=NrtListObject)
async def get_tas_run(run_id: uuid.UUID, db: DbDep) -> NrtListObject:
    return await _run_report(db, run_id, "TAS")


@router.get("/tas/test-runs/{run_id}/scenarios", response_model=list[QualityGateScenarioOut])
async def list_tas_run_scenarios(run_id: uuid.UUID, db: DbDep) -> list[QualityGateScenarioOut]:
    return await _run_report_scenarios(db, run_id, "TAS")


@router.get("/nrts/test-runs/{run_id}", response_model=NrtListObject)
async def get_nrt_run(run_id: uuid.UUID, db: DbDep) -> NrtListObject:
    return await _run_report(db, run_id, quality_gate_svc.NRT_ORIGIN)


@router.get("/nrts/test-runs/{run_id}/scenarios", response_model=list[QualityGateScenarioOut])
async def list_nrt_run_scenarios(run_id: uuid.UUID, db: DbDep) -> list[QualityGateScenarioOut]:
    return await _run_report_scenarios(db, run_id, quality_gate_svc.NRT_ORIGIN)
