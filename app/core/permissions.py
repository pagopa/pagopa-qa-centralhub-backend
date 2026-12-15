from __future__ import annotations

from typing import TypedDict

from app.models.role import Role


class CatalogEntry(TypedDict):
    key: str
    label: str
    category: str
    defaults: dict[str, bool]


ACTION_CATALOG: list[CatalogEntry] = [
    {
        "key": "view:overview",
        "label": "Overview",
        "category": "Generale",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": True},
    },
    {
        "key": "view:inbox",
        "label": "Messaggi",
        "category": "Generale",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:bdd",
        "label": "Gherkin Generator (visualizza)",
        "category": "BDD",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "manage:bdd",
        "label": "Gherkin Generator (crea/modifica + impostazioni)",
        "category": "BDD",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:jira",
        "label": "KPI Jira",
        "category": "Project Tracking",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:data_hub",
        "label": "Data Hub (PSP Commissioni, Posizioni GPD)",
        "category": "Data Hub",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:pagopa_numbers",
        "label": "pagoPA in numeri",
        "category": "Data Hub",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:sanp_health",
        "label": "SANP Health",
        "category": "Test Results",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:nrt_metrics",
        "label": "NRT Metrics",
        "category": "Test Results",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:docs",
        "label": "Docs & Decks",
        "category": "Knowledge Base",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": True},
    },
    {
        "key": "manage:integrations",
        "label": "Settings: Integrazioni",
        "category": "Amministrazione",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": False, "guest": False},
    },
    {
        "key": "sync:trigger",
        "label": "Azioni di Sync (↻)",
        "category": "Generale",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:api_docs",
        "label": "API Docs (Swagger)",
        "category": "Amministrazione",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:data_quality",
        "label": "Data Quality (visualizza)",
        "category": "Data Quality",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "manage:data_quality",
        "label": "Data Quality (crea/modifica controlli e istanze)",
        "category": "Data Quality",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:tas_nrts",
        "label": "TAS NRTs (visualizza)",
        "category": "Test automation service - Test Results",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:tas_report",
        "label": "TAS (report della singola run)",
        "category": "Test automation service - Test Results",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": True},
    },
    {
        "key": "view:qg_nrts",
        "label": "Quality Gate (visualizza)",
        "category": "Quality Gate",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:qg_report",
        "label": "Quality Gate (report della singola run)",
        "category": "Quality Gate",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": True},
    },
    {
        "key": "run:qg",
        "label": "Quality Gate (lancia esecuzione)",
        "category": "Quality Gate",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": True, "guest": False},
    },
    {
        "key": "run:tas",
        "label": "TAS (lancia ed elimina esecuzione)",
        "category": "Test automation service - Test Results",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": True, "guest": False},
    },
    {
        "key": "run:nrt",
        "label": "NRTs (lancia ed elimina esecuzione)",
        "category": "Test Results",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:nrts",
        "label": "NRTs (visualizza)",
        "category": "Test Results",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:nrts_report",
        "label": "NRTs (report della singola run)",
        "category": "Test Results",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": True},
    },
    {
        "key": "view:flaky",
        "label": "Scenari flaky (visualizza)",
        "category": "Test Results",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": True},
    },
    {
        "key": "manage:flaky",
        "label": "Scenari flaky (marca/smarca, ricalcola)",
        "category": "Test Results",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "view:ea_map",
        "label": "EA Map (visualizza)",
        "category": "Architettura",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": True},
    },
    {
        "key": "edit:ea_map",
        "label": "EA Map (modifica legami e nodi)",
        "category": "Architettura",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": True, "guest": False},
    },
    {
        "key": "edit:ea_qa",
        "label": "EA Map (modifica dati QA manuali)",
        "category": "Architettura",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": True, "guest": False},
    },
    {
        "key": "review:ea_map",
        "label": "EA Map (revisione variazioni della sync)",
        "category": "Architettura",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": False, "guest": False},
    },
    {
        "key": "view:status_page",
        "label": "Release Status (visualizza)",
        "category": "Release Status",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": True},
    },
    {
        "key": "manage:status_page",
        "label": "Release Status (gestione catalogo)",
        "category": "Release Status",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": False, "guest": False},
    },
    {
        "key": "refresh:status_page",
        "label": "Status Page: aggiorna applicazione o prodotto",
        "category": "Release Status",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": True},
    },
    {
        "key": "view:test_lifecycle",
        "label": "Test Lifecycle (visualizza)",
        "category": "Test Lifecycle",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "edit:tl_feature",
        "label": "Test Lifecycle (modifica feature e scenari)",
        "category": "Test Lifecycle",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "review:tl_feature",
        "label": "Test Lifecycle (revisione e approvazione)",
        "category": "Test Lifecycle",
        "defaults": {"qa_manager": True, "qa_analyst": True, "qa_engineer": True, "guest": False},
    },
    {
        "key": "manage:tl_git",
        "label": "Test Lifecycle (sincronizzazione Git, PR e anomalie)",
        "category": "Test Lifecycle",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": True, "guest": False},
    },
    {
        "key": "manage:tl_scopes",
        "label": "Test Lifecycle (gestione ambiti)",
        "category": "Test Lifecycle",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": False, "guest": False},
    },
    {
        "key": "manage:tl_migration",
        "label": "Test Lifecycle (migrazione da Confluence)",
        "category": "Test Lifecycle",
        "defaults": {"qa_manager": True, "qa_analyst": False, "qa_engineer": False, "guest": False},
    },
]

ACTION_KEYS: set[str] = {entry["key"] for entry in ACTION_CATALOG}

EDITABLE_ROLES = ("qa_manager", "qa_analyst", "qa_engineer", "guest")


def compute_role_matrix(roles: list[Role]) -> dict[str, dict[str, bool]]:
    matrix: dict[str, dict[str, bool]] = {}
    for role in roles:
        if role.is_system:
            matrix[role.key] = {entry["key"]: True for entry in ACTION_CATALOG}
        else:
            matrix[role.key] = {
                entry["key"]: role.permissions.get(entry["key"], entry["defaults"][role.key])
                for entry in ACTION_CATALOG
            }
    return matrix
