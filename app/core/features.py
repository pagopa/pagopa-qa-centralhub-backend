from __future__ import annotations

from typing import TypedDict


class FeatureDefinition(TypedDict):
    key: str
    label: str
    route: str
    action: str
    external: bool


FEATURE_CATALOG: tuple[FeatureDefinition, ...] = (
    {
        "key": "overview",
        "label": "Overview",
        "route": "/",
        "action": "view:overview",
        "external": False,
    },
    {
        "key": "bdd",
        "label": "Gherkin Generator",
        "route": "/bdd",
        "action": "view:bdd",
        "external": False,
    },
    {
        "key": "settings_gherkin",
        "label": "Settings Gherkin",
        "route": "/settings/bdd",
        "action": "manage:bdd",
        "external": False,
    },
    {
        "key": "sanp_health",
        "label": "SANP Health",
        "route": "/sanp-health",
        "action": "view:sanp_health",
        "external": False,
    },
    {
        "key": "release_status",
        "label": "Release Status",
        "route": "/releases",
        "action": "view:status_page",
        "external": False,
    },
    {
        "key": "nrt_metrics",
        "label": "NRT Metrics",
        "route": "/nrt-metrics",
        "action": "view:nrt_metrics",
        "external": False,
    },
    {
        "key": "jira",
        "label": "KPI Jira",
        "route": "/jira",
        "action": "view:jira",
        "external": False,
    },
    {
        "key": "psp_fees",
        "label": "PSP Commissioni",
        "route": "/data-hub/psp-fees",
        "action": "view:data_hub",
        "external": False,
    },
    {
        "key": "gpd_positions",
        "label": "Posizioni Debitorie GPD",
        "route": "/data-hub/gpd-positions",
        "action": "view:data_hub",
        "external": False,
    },
    {
        "key": "pagopa_numbers",
        "label": "pagoPA in numeri",
        "route": "/pagopa-in-numeri",
        "action": "view:pagopa_numbers",
        "external": False,
    },
    {
        "key": "dq_catalog",
        "label": "Catalogo Controlli",
        "route": "/data-quality/catalog",
        "action": "view:data_quality",
        "external": False,
    },
    {
        "key": "dq_domains",
        "label": "Controlli per Dominio",
        "route": "/data-quality/domains",
        "action": "view:data_quality",
        "external": False,
    },
    {
        "key": "ea_map",
        "label": "EA Map",
        "route": "/ea-map",
        "action": "view:ea_map",
        "external": False,
    },
    {
        # EA Map tab and component section (docs/ea-map/DESIGN-apim.md): no route of its own,
        # so access to /ea-map does not depend on it
        "key": "ea_apim",
        "label": "EA Map · APIM",
        "route": "/ea-map",
        "action": "view:ea_map",
        "external": False,
    },
    {
        "key": "docs",
        "label": "Docs & Decks",
        "route": "/docs",
        "action": "view:docs",
        "external": False,
    },
    {
        "key": "api_docs",
        "label": "API Docs",
        "route": "/api-docs",
        "action": "view:api_docs",
        "external": False,
    },
    {
        "key": "nrts",
        "label": "Non-Regression Tests (NRT)",
        "route": "/nrts",
        "action": "view:nrts",
        "external": False,
    },
    {
        "key": "flaky_scenarios",
        "label": "Scenari flaky",
        "route": "/flaky-scenarios",
        "action": "view:flaky",
        "external": False,
    },
    {
        "key": "tas_nrts",
        "label": "Test automation service (TAS)",
        "route": "/tas-nrts",
        "action": "view:tas_nrts",
        "external": False,
    },
    {
        "key": "qg_nrts",
        "label": "Quality Gate",
        "route": "/quality-gate",
        "action": "view:qg_nrts",
        "external": False,
    },
    {
        "key": "test_lifecycle",
        "label": "Test Lifecycle",
        "route": "/test-lifecycle",
        "action": "view:test_lifecycle",
        "external": False,
    },
)

# Features that are hidden until a superadmin enables them (no DB row = disabled).
DEFAULT_DISABLED_FEATURES = frozenset({"test_lifecycle", "pagopa_numbers", "ea_apim"})

FEATURE_KEYS = frozenset(feature["key"] for feature in FEATURE_CATALOG)
