from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import (
    bdd,
    coverage,
    dashboards,
    docs,
    dq,
    ea,
    ea_apim,
    features,
    flaky,
    gpd_position,
    health,
    integrations,
    jira,
    messaging,
    meta,
    notifications,
    overview,
    pagopa_numbers,
    perf,
    psp_fee,
    quality_gate,
    releases,
    roles,
    run_launch,
    runs,
    sanp_health,
    suites,
    test_lifecycle,
    test_lifecycle_migration,
    test_lifecycle_test_objects,
    test_lifecycle_traceability,
    test_metrics,
    tm,
    users,
)

router = APIRouter()

router.include_router(health.router, tags=["health"])
router.include_router(bdd.router, prefix="/bdd", tags=["bdd"])
router.include_router(overview.router, prefix="/overview", tags=["overview"])
router.include_router(runs.router, prefix="/runs", tags=["runs"])
router.include_router(features.router, prefix="/features", tags=["features"])
router.include_router(psp_fee.router, prefix="/psp-fees", tags=["psp-fees"])
router.include_router(gpd_position.router, prefix="/gpd-position", tags=["gpd-position"])
router.include_router(pagopa_numbers.router, prefix="/pagopa-in-numeri", tags=["pagopa-in-numeri"])
router.include_router(sanp_health.router, prefix="/sanp-health", tags=["sanp-health"])
router.include_router(ea_apim.router, prefix="/ea/apim", tags=["ea-map"])
router.include_router(ea.router, prefix="/ea", tags=["ea-map"])
router.include_router(coverage.router, prefix="/coverage", tags=["coverage"])
router.include_router(jira.router, prefix="/jira", tags=["jira"])
router.include_router(releases.router, prefix="/releases", tags=["releases"])
router.include_router(docs.router, prefix="/docs", tags=["docs"])
router.include_router(dq.router, prefix="/dq", tags=["dq"])
router.include_router(perf.router, prefix="/perf", tags=["perf"])
router.include_router(dashboards.router, prefix="/dashboards", tags=["dashboards"])
router.include_router(integrations.router, prefix="/integrations", tags=["integrations"])
router.include_router(users.router, prefix="/users", tags=["users"])
router.include_router(roles.router, prefix="/roles", tags=["roles"])
router.include_router(messaging.router, prefix="/messaging", tags=["messaging"])
router.include_router(notifications.router, prefix="/notifications", tags=["notifications"])
router.include_router(tm.router, prefix="/tm", tags=["tm"])
router.include_router(test_metrics.router, prefix="/test-metrics", tags=["test-metrics"])
router.include_router(run_launch.router, prefix="/test-metrics", tags=["test-metrics"])
router.include_router(suites.router, prefix="/suites", tags=["suites"])
router.include_router(quality_gate.router, prefix="/quality-gate", tags=["quality-gate"])
router.include_router(flaky.router, prefix="/flaky", tags=["flaky"])
router.include_router(meta.router, prefix="/meta", tags=["meta"])
router.include_router(test_lifecycle.router, prefix="/test-lifecycle", tags=["test-lifecycle"])
router.include_router(
    test_lifecycle_migration.router, prefix="/test-lifecycle", tags=["test-lifecycle"]
)
router.include_router(
    test_lifecycle_test_objects.router, prefix="/test-lifecycle", tags=["test-lifecycle"]
)
router.include_router(
    test_lifecycle_traceability.router, prefix="/test-lifecycle", tags=["test-lifecycle"]
)
