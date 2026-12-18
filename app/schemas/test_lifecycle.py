from __future__ import annotations

import enum
import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import settings
from app.models.test_lifecycle import (
    TlFeatureStatus,
    TlIssueKind,
    TlIssueStatus,
    TlPolarity,
    TlRevisionStatus,
    TlScenarioKind,
)
from app.services.test_lifecycle.repo_path import validate_repo_path

SCOPE_CODE_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9]{1,19}$")


def _check_scope_code(value: str) -> str:
    if not SCOPE_CODE_PATTERN.fullmatch(value):
        raise ValueError(
            "Il codice deve iniziare con una lettera e contenere solo lettere e cifre "
            "(2-20 caratteri)"
        )
    return value


# ── Ambiti ────────────────────────────────────────────────────────────────────

_JIRA_KEY = r"[A-Z][A-Z0-9]+-\d+"
_JIRA_URL_KEY_RE = re.compile(
    rf"(?:/browse/|[?&]selectedIssue=)({_JIRA_KEY})(?=$|[?#&/])", re.IGNORECASE
)


def normalize_jira_key(value: str | None) -> str | None:
    """Turn a Jira URL into its upper-case key; a bare key is left to the field's own check.

    Anything else is returned unchanged, so the field's own check keeps raising its message.
    """
    if value is None:
        return None
    match = _JIRA_URL_KEY_RE.search(value.strip())
    return match.group(1).upper() if match else value


def check_epic_key(value: str | None) -> str | None:
    """Epic QA: chiave del progetto Jira dei task QA (es. PQ-495)."""
    if value is None:
        return None
    value = (normalize_jira_key(value) or value).strip()
    project = re.escape(settings.tl_jira_project)
    if not re.fullmatch(rf"{project}-\d+", value):
        raise ValueError(f"Epic QA non valida: atteso {settings.tl_jira_project}-<numero>")
    return value


# The areas the QA team serves; a scope belongs to exactly one of them.
SCOPE_AREAS = ("Core", "Touchpoint")


def normalize_area(value: str | None) -> str | None:
    """The canonical area matching `value` (case and spaces ignored), else None."""
    wanted = (value or "").strip().lower()
    return next((a for a in SCOPE_AREAS if a.lower() == wanted), None)


def _check_area(value: str | None) -> str:
    area = normalize_area(value)
    if area is None:
        raise ValueError(f"Area non valida: scegli tra {' e '.join(SCOPE_AREAS)}")
    return area


def _check_owner_team(value: str | None) -> str | None:
    value = (value or "").strip()
    if len(value) > 255:
        raise ValueError("Il team owner non può superare 255 caratteri")
    return value or None


_REFERENCE_ENVS = ("DEV", "UAT", "PROD", "ALL")


def _check_reference_env(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip().upper()
    if not value:
        return None
    if value not in _REFERENCE_ENVS:
        raise ValueError("Ambiente di riferimento non valido: DEV, UAT, PROD o ALL")
    return value


def _check_test_object(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


# a declared test object name: the spelling the test results will carry (e.g. `fdr3`, `POS e2e`)
_TEST_OBJECT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,99}")
MAX_RESULT_SOURCES = 20


def _check_new_test_object_name(value: str) -> str:
    value = " ".join(value.split())
    if not _TEST_OBJECT_NAME_RE.fullmatch(value):
        raise ValueError(
            "Il nome del test object deve iniziare con una lettera o una cifra e contenere solo "
            "lettere, cifre, spazi, punti, trattini e underscore (al massimo 100 caratteri)"
        )
    return value


def _check_component(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if len(value) > 100:
        raise ValueError("Il componente Jira non può superare 100 caratteri")
    return value or None


class TlScopeCreate(BaseModel):
    code: str
    name: str
    area: str  # one of SCOPE_AREAS
    repo_folder: str | None = None
    # only when the team differs from the area; empty = the area itself (set by the service)
    owner_team: str | None = None
    jira_qa_epic_key: str | None = None
    jira_component: str | None = None
    # name of the component under test the scope is linked to (one of the candidates)
    test_object: str | None = None

    _validate_code = field_validator("code")(_check_scope_code)
    _validate_area = field_validator("area")(_check_area)
    _validate_owner_team = field_validator("owner_team")(_check_owner_team)
    _validate_epic = field_validator("jira_qa_epic_key")(check_epic_key)
    _validate_component = field_validator("jira_component")(_check_component)
    _validate_test_object = field_validator("test_object")(_check_test_object)


class TlScopeOrder(BaseModel):
    """The scopes of an area in the order their cards are shown."""

    scope_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)

    @field_validator("scope_ids")
    @classmethod
    def _no_duplicates(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("Ambito ripetuto nell'ordine")
        return value


class TlScopeUpdate(BaseModel):
    code: str | None = None
    name: str | None = None
    area: str | None = None  # when sent, one of SCOPE_AREAS (it cannot be cleared)
    repo_folder: str | None = None
    owner_team: str | None = None
    jira_qa_epic_key: str | None = None
    jira_component: str | None = None
    test_object: str | None = None

    _validate_area = field_validator("area")(_check_area)
    _validate_owner_team = field_validator("owner_team")(_check_owner_team)
    _validate_epic = field_validator("jira_qa_epic_key")(check_epic_key)
    _validate_component = field_validator("jira_component")(_check_component)
    _validate_test_object = field_validator("test_object")(_check_test_object)

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str | None) -> str | None:
        return None if value is None else _check_scope_code(value)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            raise ValueError("Il nome non può essere nullo")
        return value


class TlTestObjectOut(BaseModel):
    """A traceability object (`id` set) or a name only known from the test results or the Status
    Page (`id` None)."""

    id: uuid.UUID | None = None
    name: str
    scope_count: int = 0
    reference_env: str | None = None
    # the test suite names whose results count for this object
    result_sources: list[str] = []
    # some test results carry this name (a row: one of its result sources)
    has_runs: bool = False


class TlTestObjectCreate(BaseModel):
    """An empty traceability object, linked to scopes and suites afterwards."""

    name: str

    _validate_name = field_validator("name")(_check_new_test_object_name)


class TlTestObjectPatch(BaseModel):
    """Only the fields sent are changed. A new `name` renames the object; if one with that name
    already exists the two are merged. `result_sources` replaces the list: every name must be
    carried by some test suite."""

    reference_env: str | None = None
    name: str | None = None
    result_sources: list[str] | None = Field(default=None, max_length=MAX_RESULT_SOURCES)

    _validate_env = field_validator("reference_env")(_check_reference_env)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        return None if value is None else _check_new_test_object_name(value)


class TlMoveRequest(BaseModel):
    """Move features to another scope; they take its code, number and scenario tags."""

    feature_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)
    target_scope_id: uuid.UUID
    actor_email: str


class TlMoveItem(BaseModel):
    feature_id: uuid.UUID
    old_code: str
    new_code: str
    old_scope_code: str
    new_scope_code: str


class TlMoveResult(BaseModel):
    moved: list[TlMoveItem] = []
    skipped: list[uuid.UUID] = []
    # set when the migration pull requests could not be refreshed (the move itself is done)
    alignment_error: str | None = None


class TlBlockedFeature(BaseModel):
    feature_id: uuid.UUID
    code: str
    reasons: list[str]


class TlScopeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    area: str | None = None
    repo_folder: str | None = None
    owner_team: str | None = None
    jira_qa_epic_key: str | None = None
    jira_component: str | None = None
    test_object_id: uuid.UUID | None = None
    # name of the linked test object (filled by the service)
    test_object: str | None = None
    next_feature_number: int
    position: int | None = None
    created_at: datetime
    updated_at: datetime
    # set on a code rename when the migration pull requests could not be refreshed
    alignment_error: str | None = None
    feature_count: int = 0
    # by status shown (draft, in_review, designed, implemented); `running_count` is a badge
    status_counts: dict[str, int] = {}
    running_count: int = 0
    nrt_pass_rate: float | None = None
    deletable: bool = True


# ── Feature, revisioni, scenari ───────────────────────────────────────────────

PQ_KEY_PATTERN = re.compile(r"^PQ-\d+$")
ISSUE_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
FEATURE_TITLE_MAX = 255  # limite della colonna tl_feature_revisions.title
SCENARIO_TITLE_MAX = 500
COMMENT_MAX_LEN = 5000  # corpo dei commenti e nota di "richiedi modifiche"

_DESCRIPTION_FORBIDDEN_RE = re.compile(
    r"^(@|#|(Funzionalit[àa]|Contesto|Scenario|Schema dello scenario|Esempi|Esempio|Regola"
    r"|Abilit[àa]|Esigenza di Business)\s*:)",
    re.IGNORECASE,
)


def _check_title(value: str, max_len: int) -> str:
    value = value.strip()
    if not value:
        raise ValueError("Il titolo non può essere vuoto")
    if "\n" in value or "\r" in value:
        raise ValueError("Il titolo deve stare su una sola riga")
    if len(value) > max_len:
        raise ValueError(f"Il titolo può avere al massimo {max_len} caratteri")
    return value


def _feature_title(value: str) -> str:
    return _check_title(value, FEATURE_TITLE_MAX)


def _scenario_title(value: str) -> str:
    return _check_title(value, SCENARIO_TITLE_MAX)


def _check_pattern(value: str | None, pattern: re.Pattern[str], label: str) -> str | None:
    if value is None:
        return None
    value = normalize_jira_key(value) or value
    if not pattern.fullmatch(value):
        raise ValueError(f"Chiave Jira non valida per {label}")
    return value


def _check_description(value: str | None) -> str | None:
    if value is None:
        return None
    for line in value.splitlines():
        if _DESCRIPTION_FORBIDDEN_RE.match(line.strip()):
            raise ValueError(
                "La descrizione non può contenere righe che iniziano con @, # "
                "o con una parola chiave di sezione Gherkin"
            )
    return value


URL_MAX_LEN = 1024
_URL_SCHEME_RE = re.compile(r"^https?://\S", re.IGNORECASE)


def _check_url(value: str | None) -> str | None:
    """Link su una sola riga, http(s); vuoto → null (finisce nel feature file generato)."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if any(c in value for c in "\r\n\v\f\x85\u2028\u2029"):
        raise ValueError("Il link deve stare su una sola riga")
    if not _URL_SCHEME_RE.match(value):
        raise ValueError("Il link deve iniziare con http:// o https://")
    if len(value) > URL_MAX_LEN:
        raise ValueError(f"Il link può avere al massimo {URL_MAX_LEN} caratteri")
    return value


_EXTRA_TAG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,49}$")


_IDENTITY_NAME_RE = re.compile(r"^[A-Z0-9]+_\d{3}(_\d{2})?$")
_POLARITY_NAMES = ("positive", "negative", "positivo", "negativo")
TestType = Literal["integration", "e2e", "api"]


def _check_extra_tags(value: list[str] | None) -> list[str] | None:
    """Format only, plus the names that never belong here: polarity has its own field and the
    identity tags are generated. Status, flaky and custom tags are all accepted (the standard
    is enforced when the feature is sent to review, not when saving)."""
    if value is None:
        return None
    bad = [t for t in value if not _EXTRA_TAG_RE.match(t)]
    if bad:
        raise ValueError(f"Tag non validi: {', '.join(bad)} (senza @, lettere, numeri, _ e -)")
    reserved = [t for t in value if t in _POLARITY_NAMES or _IDENTITY_NAME_RE.match(t)]
    if reserved:
        raise ValueError(
            f"Tag riservati: {', '.join(reserved)} "
            "(la polarità e l'identità non sono tag aggiuntivi)"
        )
    return list(dict.fromkeys(value))


class TlExamples(BaseModel):
    headers: list[str]
    rows: list[list[str]] = []

    @model_validator(mode="after")
    def _check(self) -> TlExamples:
        if not self.headers or any(not h.strip() for h in self.headers):
            raise ValueError("Gli Esempi richiedono intestazioni non vuote")
        if len(set(self.headers)) != len(self.headers):
            raise ValueError("Le intestazioni degli Esempi devono essere uniche")
        if any(len(r) != len(self.headers) for r in self.rows):
            raise ValueError("Ogni riga degli Esempi deve avere tante celle quante le intestazioni")
        return self


class TlFeatureCreate(BaseModel):
    scope_id: uuid.UUID
    title: str
    design_owner_id: uuid.UUID | None = None
    test_type: TestType | None = None
    # a free number of the scope (a gap) or the next one; None = next in sequence
    number: int | None = Field(default=None, ge=1)
    actor_email: str

    _v_title = field_validator("title")(_feature_title)


class TlFreeNumbers(BaseModel):
    """Numbers that can be given to a new feature (of a scope) or scenario (of a feature)."""

    free: list[int]  # gaps left by deletions, ascending
    next: int  # the next number in sequence


class TlFeatureUpdate(BaseModel):
    design_owner_id: uuid.UUID | None = None
    reviewer_id: uuid.UUID | None = None
    impl_owner_id: uuid.UUID | None = None
    jira_design_key: str | None = None
    jira_impl_key: str | None = None
    jira_qa_epic_key: str | None = None
    test_type: TestType | None = None
    migration_note: str | None = Field(default=None, max_length=20000)
    target_path: str | None = None
    actor_email: str

    _validate_epic = field_validator("jira_qa_epic_key")(check_epic_key)

    @field_validator("target_path")
    @classmethod
    def _v_target_path(cls, value: str | None) -> str | None:
        return None if value is None else validate_repo_path(value)

    @field_validator("jira_design_key")
    @classmethod
    def _v_design(cls, value: str | None) -> str | None:
        return _check_pattern(value, PQ_KEY_PATTERN, "la progettazione (es. PQ-12)")

    @field_validator("jira_impl_key")
    @classmethod
    def _v_impl(cls, value: str | None) -> str | None:
        return _check_pattern(value, ISSUE_KEY_PATTERN, "l'implementazione (es. ABC-12)")


class TlRevisionUpdate(BaseModel):
    lock_version: int
    actor_email: str
    title: str | None = None
    description: str | None = None
    background_steps: str | None = None
    requirements_url: str | None = Field(default=None, max_length=1024)
    product_issue_key: str | None = None
    reverse_engineering: bool | None = None
    design_estimate_days: Decimal | None = Field(default=None, ge=0, max_digits=5, decimal_places=1)
    impl_estimate_days: Decimal | None = Field(default=None, ge=0, max_digits=5, decimal_places=1)

    @field_validator("title")
    @classmethod
    def _v_title(cls, value: str | None) -> str | None:
        if value is None:
            raise ValueError("Il titolo non può essere nullo")
        return _feature_title(value)

    _v_description = field_validator("description")(_check_description)
    _v_requirements_url = field_validator("requirements_url")(_check_url)

    @field_validator("product_issue_key")
    @classmethod
    def _v_product(cls, value: str | None) -> str | None:
        return _check_pattern(value, ISSUE_KEY_PATTERN, "l'Epic/Story prodotto")

    @field_validator("reverse_engineering")
    @classmethod
    def _v_reverse(cls, value: bool | None) -> bool:
        if value is None:
            raise ValueError("Valore non nullo richiesto")
        return value


class TlScenarioCreate(BaseModel):
    actor_email: str
    title: str
    kind: TlScenarioKind = TlScenarioKind.SCENARIO
    polarity: TlPolarity = TlPolarity.POSITIVO
    # a free number of the feature (a gap) or the next one; None = next in sequence
    number: int | None = Field(default=None, ge=1)

    _v_title = field_validator("title")(_scenario_title)


class TlScenarioUpdate(BaseModel):
    actor_email: str
    lock_version: int
    title: str | None = None
    kind: TlScenarioKind | None = None
    polarity: TlPolarity | None = None
    extra_tags: list[str] | None = None
    steps: str | None = None
    examples: TlExamples | None = None
    detail_link: str | None = Field(default=None, max_length=1024)
    position: int | None = Field(default=None, ge=1)

    @field_validator("title")
    @classmethod
    def _v_title(cls, value: str | None) -> str | None:
        if value is None:
            raise ValueError("Il titolo non può essere nullo")
        return _scenario_title(value)

    _v_tags = field_validator("extra_tags")(_check_extra_tags)
    _v_detail_link = field_validator("detail_link")(_check_url)

    @field_validator("kind", "polarity", "steps", "position", "extra_tags")
    @classmethod
    def _v_not_null(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("Valore non nullo richiesto")
        return value


class TlLineError(BaseModel):
    line: int
    message: str


class TlScenarioOut(BaseModel):
    id: uuid.UUID
    number: int
    tag: str
    position: int
    title: str
    kind: TlScenarioKind
    polarity: TlPolarity
    extra_tags: list[str] = []
    steps: str
    examples: dict[str, Any] | None = None
    detail_link: str | None = None
    errors: list[TlLineError] = []


class TlRevisionOut(BaseModel):
    id: uuid.UUID
    number: int
    status: TlRevisionStatus
    lock_version: int
    title: str
    description: str | None = None
    background_steps: str | None = None
    requirements_url: str | None = None
    product_issue_key: str | None = None
    reverse_engineering: bool = False
    design_estimate_days: Decimal | None = None
    impl_estimate_days: Decimal | None = None
    created_by: str
    approved_by: str | None = None
    approved_at: datetime | None = None
    origin: str = "hub"
    pr_number: int | None = None
    pr_url: str | None = None
    pr_state: Literal["open", "merged", "closed"] | None = None
    pr_error: str | None = None
    work_branch: str | None = None
    base_stale: bool = False
    merged_commit_sha: str | None = None
    created_at: datetime
    updated_at: datetime
    scenarios: list[TlScenarioOut] = []
    background_errors: list[TlLineError] = []


class TlFeatureListItem(BaseModel):
    id: uuid.UUID
    code: str
    number: int
    title: str | None = None
    status: TlFeatureStatus
    # what the feature is shown as (the open change's phase) and whether NRT runs it (a badge)
    display_status: TlFeatureStatus
    is_running: bool = False
    scope_id: uuid.UUID
    scope_code: str
    scope_name: str | None = None
    design_owner_id: uuid.UUID | None = None
    reviewer_id: uuid.UUID | None = None
    impl_owner_id: uuid.UUID | None = None
    test_type: str | None = None
    scenario_count: int = 0
    updated_at: datetime
    deletable: bool = True


class TlJiraLink(BaseModel):
    role: Literal["design", "impl", "qa_epic", "product"]
    key: str
    summary: str | None = None
    status: str | None = None
    category: Literal["new", "indeterminate", "done"] | None = None
    url: str | None = None
    verified: bool = False


class TlTagCleanupRow(BaseModel):
    """A scenario that carries test-type tags (they belong to the file)."""

    scenario_tag: str
    tags: list[str]


class TlTagCleanup(BaseModel):
    rows: list[TlTagCleanupRow] = []
    proposed_test_type: TestType | None = None
    conflict: str | None = None


class TlTagCleanupApply(BaseModel):
    actor_email: str


class TlJiraHistoryRow(BaseModel):
    """Jira tasks and epic used by one revision of a feature."""

    revision_number: int
    revision_status: TlRevisionStatus
    is_current: bool
    design: TlJiraLink | None = None
    impl: TlJiraLink | None = None
    qa_epic: TlJiraLink | None = None


class TlFeatureDetail(BaseModel):
    id: uuid.UUID
    code: str
    number: int
    status: TlFeatureStatus
    display_status: TlFeatureStatus
    is_running: bool = False
    scope_id: uuid.UUID
    scope_code: str
    scope_name: str | None = None
    design_owner_id: uuid.UUID | None = None
    reviewer_id: uuid.UUID | None = None
    impl_owner_id: uuid.UUID | None = None
    test_type: str | None = None
    jira_design_key: str | None = None
    jira_impl_key: str | None = None
    created_by: str
    created_at: datetime
    updated_at: datetime
    working_revision: TlRevisionOut | None = None
    published_revision: TlRevisionOut | None = None
    transitions: list[TlTransitionOut] = []
    git_path: str | None = None
    target_path: str | None = None
    file_path: str | None = None
    open_issues: int = 0
    jira: list[TlJiraLink] = []
    jira_history: list[TlJiraHistoryRow] = []
    jira_error: str | None = None
    jira_qa_epic_key: str | None = None
    jira_qa_epic_effective: str | None = None
    jira_warning: str | None = None
    migration_note: str | None = None
    migrated_from: dict[str, Any] | None = None
    alignment_pending: bool = False
    import_source: dict[str, Any] | None = None


# ── Workflow e storico ────────────────────────────────────────────────────────

class TlTransitionAction(str, enum.Enum):
    SUBMIT = "submit"
    APPROVE = "approve"
    REQUEST_CHANGES = "request_changes"
    REOPEN = "reopen"
    WITHDRAW_APPROVAL = "withdraw_approval"
    WITHDRAW = "withdraw"


class TlTransitionRequest(BaseModel):
    action: TlTransitionAction
    actor_email: str
    note: str | None = None
    # only for `reopen`: name of the working branch opened for the changes (default generated)
    branch_name: str | None = None

    @field_validator("note")
    @classmethod
    def _v_note(cls, value: str | None) -> str | None:
        # Stesso limite del corpo dei commenti: la nota diventa un commento di review.
        if value is not None and len(value.strip()) > COMMENT_MAX_LEN:
            raise ValueError(f"La nota non può superare {COMMENT_MAX_LEN} caratteri")
        return value


class TlPrRequest(BaseModel):
    actor_email: str


BranchSyncState = Literal[
    "no_branch",
    "branch_missing",
    "file_missing",
    "in_sync",
    "hub_ahead",
    "repo_ahead",
    "diverged",
    "unreachable",
    "not_configured",
]


class TlBranchSync(BaseModel):
    """Comparison of a draft with its working branch in the central repository."""

    branch: str | None = None
    state: BranchSyncState
    hub_unsynced: bool = False
    repo_changed: bool = False
    compare_url: str | None = None


class TlBranchPush(BaseModel):
    actor_email: str
    overwrite: bool = False


class TlBranchPull(BaseModel):
    actor_email: str


class TlGitSyncSummaryOut(BaseModel):
    prs_merged: int
    prs_closed: int
    files_imported: int
    issues_opened: int
    steps_indexed: bool
    head_sha: str
    full_resync: bool = False


class TlGitStatusOut(BaseModel):
    configured: bool
    last_main_sha: str | None = None
    last_run_at: datetime | None = None
    last_error: str | None = None
    last_summary: dict[str, Any] | None = None


class TlTransitionOut(BaseModel):
    action: TlTransitionAction
    allowed: bool
    reasons: list[str] = []


class TlHistoryItem(BaseModel):
    kind: Literal["event", "version"]
    at: datetime
    actor: str | None = None
    action: str | None = None
    detail: dict[str, Any] | None = None
    version_id: uuid.UUID | None = None


class TlVersionOut(BaseModel):
    id: uuid.UUID
    feature_id: uuid.UUID
    revision_id: uuid.UUID
    origin: str
    snapshot: dict[str, Any]
    commit_sha: str | None = None
    actor: str
    created_at: datetime

# ── Commenti di review, anteprima, validazione live ──────────────────────────


class TlCommentCreate(BaseModel):
    actor_email: str
    body: str
    scenario_id: uuid.UUID | None = None

    @field_validator("body")
    @classmethod
    def _body(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Il commento non può essere vuoto")
        if len(value) > COMMENT_MAX_LEN:
            raise ValueError(f"Il commento non può superare {COMMENT_MAX_LEN} caratteri")
        return value


class TlCommentResolve(BaseModel):
    actor_email: str
    resolved: bool


class TlCommentOut(BaseModel):
    id: uuid.UUID
    revision_id: uuid.UUID
    scenario_id: uuid.UUID | None = None
    scenario_tag: str | None = None
    author: str
    body: str
    resolved: bool
    created_at: datetime


class TlPreviewError(BaseModel):
    scenario_tag: str | None = None
    line: int
    message: str


class TlPreviewOut(BaseModel):
    file: str
    errors: list[TlPreviewError] = []


class TlSynopsisOut(BaseModel):
    synopsis: str
    max_words: int
    model: str


class TlGherkinValidateRequest(BaseModel):
    steps: str
    kind: TlScenarioKind = TlScenarioKind.SCENARIO
    examples: TlExamples | None = None
    background: bool = False


class TlGherkinValidateOut(BaseModel):
    errors: list[TlLineError] = []



# ── Anomalie ─────────────────────────────────────────────────────────────────


class TlIssueOut(BaseModel):
    id: uuid.UUID
    feature_id: uuid.UUID | None = None
    revision_id: uuid.UUID | None = None
    kind: TlIssueKind
    status: TlIssueStatus
    path: str | None = None
    commit_sha: str | None = None
    detail: dict[str, Any] = {}
    created_at: datetime
    updated_by: str | None = None
    updated_at: datetime
    feature_code: str | None = None
    feature_title: str | None = None


class TlAdoptRequest(BaseModel):
    actor_email: str
    scope_code: str | None = None


class TlAdoptOut(BaseModel):
    feature_id: uuid.UUID
    code: str
    alignment_pending: bool
    pr_url: str | None = None
    pr_error: str | None = None


class TlIssueActor(BaseModel):
    actor_email: str


class TlRestoreHeaderOut(BaseModel):
    pr_url: str | None = None
    pr_error: str | None = None


class TlIssueUpdate(BaseModel):
    status: Literal["acknowledged", "resolved"]
    actor_email: str


# ── Indice degli step ────────────────────────────────────────────────────────


class TlStepPhraseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    keyword: Literal["given", "when", "then"]
    text: str
    occurrences: int
    implemented: bool


# ── Riallineamento a tre vie (fase 2) ──────────────────────────────────────────

RebaseSide = Literal["git", "draft"]


class TlScenarioContentOut(BaseModel):
    position: int
    title: str
    kind: TlScenarioKind
    polarity: TlPolarity
    extra_tags: list[str] = []
    steps: str
    examples: dict[str, Any] | None = None
    detail_link: str | None = None


class TlRebaseScenario(BaseModel):
    scenario_id: uuid.UUID
    tag: str
    base: TlScenarioContentOut | None = None
    git: TlScenarioContentOut | None = None
    draft: TlScenarioContentOut | None = None
    conflict: bool = False


class TlRebaseField(BaseModel):
    field: Literal["title", "description", "background"]
    base: str | None = None
    git: str | None = None
    draft: str | None = None
    conflict: bool = False


class TlRebaseView(BaseModel):
    revision_id: uuid.UUID
    base_revision_id: uuid.UUID | None = None
    published_revision_id: uuid.UUID | None = None
    lock_version: int
    metadata: list[TlRebaseField] = []
    scenarios: list[TlRebaseScenario] = []


class TlRebaseApply(BaseModel):
    lock_version: int
    actor_email: str
    choices: dict[str, RebaseSide] = {}


# ── Jira (fase 3) ──────────────────────────────────────────────────────────────


class TlJiraActorRequest(BaseModel):
    actor_email: str
    # Epic QA for a task creation when the feature and its scope have none (saved on the feature)
    epic_key: str | None = Field(default=None, max_length=32)

    _validate_epic = field_validator("epic_key")(check_epic_key)



# ── NRT (fase 4) ───────────────────────────────────────────────────────────────


class TlNrtEnvResult(BaseModel):
    env: str
    status: str
    run_id: uuid.UUID
    run_at: datetime | None = None
    allure_url: str | None = None
    origin: str | None = None


class TlScenarioNrt(BaseModel):
    scenario_id: uuid.UUID
    number: int
    tag: str
    title: str
    envs: list[TlNrtEnvResult] = []
    pass_rate: float | None = None
    runs: int = 0
    flaky: bool = False
    last_run_at: datetime | None = None


class TlFeatureNrt(BaseModel):
    feature_id: uuid.UUID
    last_run_at: datetime | None = None
    pass_rate: float | None = None
    scenarios: list[TlScenarioNrt] = []


class TlNrtRunLink(BaseModel):
    execution_id: uuid.UUID
    feature_id: uuid.UUID
    feature_code: str
    scenario_tag: str


# ── Migrazione (fase 5) ────────────────────────────────────────────────────────


class TlMigrationProblem(BaseModel):
    code: str
    message: str


class TlMigrationItemOut(BaseModel):
    id: uuid.UUID
    page_id: str | None = None
    page_title: str | None = None
    page_url: str | None = None
    file_path: str | None = None
    scope_code: str
    number: int | None = None
    title: str
    status: TlFeatureStatus
    decision: str
    problems: list[TlMigrationProblem] = []
    proposal: dict[str, Any] = {}
    overrides: dict[str, Any] = {}
    effective: dict[str, Any] = {}
    feature_id: uuid.UUID | None = None
    executed_at: datetime | None = None


class TlMigrationScopeOut(BaseModel):
    scope_code: str
    items: int = 0
    pending: int = 0
    confirmed: int = 0
    excluded: int = 0
    executed: int = 0
    with_problems: int = 0
    executed_at: datetime | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    pr_state: str | None = None
    pr_error: str | None = None
    confluence_errors: list[dict[str, Any]] = []


class TlMigrationTagOut(BaseModel):
    name: str
    occurrences: int
    decision: str
    category: bool = False  # già tra i tag di categoria


class TlMigrationSummary(BaseModel):
    status: str
    analyzed_at: datetime | None = None
    error: str | None = None
    confluence_write: bool = False
    scopes: list[TlMigrationScopeOut] = []
    tags: list[TlMigrationTagOut] = []


# ── Importa da Git ─────────────────────────────────────────────────────────────


class TlImportGitRequest(BaseModel):
    actor_email: str
    lock_version: int
    url: str = Field(max_length=2000)


UPLOAD_MAX_CHARS = 1_048_576


class TlImportFileSource(BaseModel):
    """Where a feature file comes from: uploaded by the browser or a GitHub blob link."""

    source: Literal["upload", "git"]
    filename: str | None = Field(default=None, max_length=255)
    content: str | None = Field(default=None, max_length=UPLOAD_MAX_CHARS)
    url: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _v_source(self) -> TlImportFileSource:
        if self.source == "upload":
            if not self.content:
                raise ValueError("Manca il contenuto del file")
            if not (self.filename or "").lower().endswith(".feature"):
                raise ValueError("Serve un file .feature")
        elif not (self.url or "").strip():
            raise ValueError("Manca il link al file su GitHub")
        return self


class TlImportPreviewRequest(TlImportFileSource):
    scope_id: uuid.UUID
    actor_email: str


class TlExistingFeatureRef(BaseModel):
    id: uuid.UUID
    code: str


class TlImportPreview(BaseModel):
    title: str
    test_type: str | None = None
    scenarios: list[str] = []
    ignored_tags: list[str] = []
    has_header: bool = False
    source_path: str | None = None
    existing_feature: TlExistingFeatureRef | None = None


class TlFeatureImportCreate(TlFeatureCreate, TlImportFileSource):
    target_path: str | None = None

    @field_validator("target_path")
    @classmethod
    def _v_target_path(cls, value: str | None) -> str | None:
        return None if value is None or not value.strip() else validate_repo_path(value)


class TlPathCheck(BaseModel):
    exists_on_base: bool
    # the path is not under the scope's root folder: the hub would not count the file as its own
    outside_scope: bool = False


class TlScopeFolders(BaseModel):
    """Subfolders of a scope's root folder holding feature files, relative to it (`""` = the
    root). `available` is false when the repository could not be read."""

    root: str | None = None
    folders: list[str] = []
    available: bool = True


class TlImportGitResult(BaseModel):
    feature: TlFeatureDetail
    ignored_tags: list[str] = []
    replaced: int = 0


# ── Cancellazione ─────────────────────────────────────────────────────────────


class TlDeleteJiraIssue(BaseModel):
    key: str
    role: Literal["design", "impl", "qa_epic"]
    summary: str | None = None
    status: str | None = None
    url: str | None = None
    feature_code: str | None = None
    default_selected: bool


class TlDeleteBlocker(BaseModel):
    feature_id: uuid.UUID
    code: str
    reason: Literal["published", "pr_open"]


class TlDeleteAffectedFeature(BaseModel):
    id: uuid.UUID
    code: str
    title: str | None = None


class TlDeletePreview(BaseModel):
    deletable: bool
    blockers: list[TlDeleteBlocker]
    features: list[TlDeleteAffectedFeature]
    scenario_count: int
    jira_issues: list[TlDeleteJiraIssue]


class TlDeleteRequest(BaseModel):
    actor_email: str
    delete_jira_keys: list[str] = []


class TlJiraDeleteResult(BaseModel):
    key: str
    status: Literal["deleted", "failed"]
    reason: str | None = None


class TlDeleteResult(BaseModel):
    deleted_features: int
    jira_results: list[TlJiraDeleteResult]


# ── Requirements traceability ─────────────────────────────────────────────────

RequirementKindLit = Literal["brd", "srs"]
RequirementImportanceLit = Literal["must", "should", "could", "wont"]


class TlRequirementCreate(BaseModel):
    kind: RequirementKindLit
    code: str
    title: str
    description: str = ""
    notes: str = ""
    importance: RequirementImportanceLit = "should"
    req_type: Literal["F", "NF"] | None = None
    jira_issue: str | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Il titolo non può essere vuoto")
        return value[:500]


class TlRequirementUpdate(BaseModel):
    code: str | None = None
    title: str | None = None
    description: str | None = None
    notes: str | None = None
    importance: RequirementImportanceLit | None = None
    req_type: Literal["F", "NF"] | None = None
    jira_issue: str | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, value: str | None) -> str | None:
        if value is None:
            raise ValueError("Il titolo non può essere nullo")
        value = value.strip()
        if not value:
            raise ValueError("Il titolo non può essere vuoto")
        return value[:500]


class TlRequirementLinkSet(BaseModel):
    ids: list[uuid.UUID]


class TlWaive(BaseModel):
    testable: bool
    reason: str | None = None


class TlRequirementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    test_object_id: uuid.UUID
    document_id: uuid.UUID | None = None
    kind: RequirementKindLit
    code: str
    # the initiative the code belongs to (`PFM-1`); None for a non-standard imported id
    initiative: str | None = None
    doc_ref: str | None = None
    title: str
    description: str
    notes: str
    importance: RequirementImportanceLit
    req_type: str | None = None
    jira_issue: str | None = None
    origin: Literal["document", "manual"]
    doc_state: Literal["in_sync", "changed", "missing_in_document"] | None = None
    testable: bool
    waiver_reason: str | None = None
    review_needed: bool
    nonstandard_code: bool = False
    brd_ids: list[uuid.UUID] = []
    srs_ids: list[uuid.UUID] = []


_INITIATIVE_RE = re.compile(r"^[A-Za-z0-9]+-\d+$")


def _check_initiative(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) > 32 or not _INITIATIVE_RE.match(value):
        raise ValueError("Iniziativa non valida: atteso un formato come PFM-1")
    return value


class TlDocumentCreate(BaseModel):
    kind: Literal["brd", "srs"]
    url: str
    actor_email: str | None = None
    initiative: str | None = None

    _validate_initiative = field_validator("initiative")(_check_initiative)


class TlSyncRequest(BaseModel):
    actor_email: str | None = None
    initiative: str | None = None

    _validate_initiative = field_validator("initiative")(_check_initiative)


class TlDocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    test_object_id: uuid.UUID
    kind: Literal["brd", "srs"]
    # the initiative of the requirement ids in the document; known after the first sync
    initiative: str | None = None
    url: str
    confluence_page_id: str | None = None
    title: str | None = None
    doc_version: int | None = None
    last_synced_at: datetime | None = None
    last_synced_by: str | None = None
    requirement_count: int = 0


class TlSyncDiff(BaseModel):
    added: list[str] = []
    changed: list[dict[str, Any]] = []
    removed: list[str] = []


class TlSyncOut(BaseModel):
    id: uuid.UUID
    test_object_id: uuid.UUID
    document_id: uuid.UUID | None = None
    actor: str
    created_at: datetime
    acknowledged_at: datetime | None = None
    diff: TlSyncDiff
    warnings: list[str] = []


class TlLinkSuggestion(BaseModel):
    srs_id: uuid.UUID
    srs_code: str
    brd_id: uuid.UUID
    brd_code: str


class TlTraceScenario(BaseModel):
    scenario_id: uuid.UUID
    scenario_tag: str
    title: str
    feature_id: uuid.UUID
    feature_code: str
    feature_title: str
    feature_status: str
    test_type: str | None = None
    status_tag: str
    flaky: bool = False
    published: bool
    # last result in the selected environment: PASSED | FAILED | BROKEN | None (not run)
    result: str | None = None
    run_id: uuid.UUID | None = None
    run_at: datetime | None = None
    allure_url: str | None = None
    via_srs: str | None = None  # code of the SRS the scenario is tagged with (BRD rows only)
    scope_code: str | None = None  # the scope holding the scenario (a test object has several)


class TlTraceExternal(BaseModel):
    name: str | None = None
    status: str
    run_id: uuid.UUID | None = None
    run_at: datetime | None = None
    allure_url: str | None = None


class TlTraceResult(BaseModel):
    state: Literal["green", "amber", "red", "grey"]
    satisfaction: float | None = None
    passed: int = 0
    total: int = 0
    external: list[TlTraceExternal] = []


class TlTraceRequirement(TlRequirementOut):
    coverage: Literal["none", "planned", "hollow", "covered"] = "none"
    # result state in each environment of the latest runs (green | amber | red | grey)
    env_states: dict[str, str] = {}
    test_types: list[str] = []
    scenarios: list[TlTraceScenario] = []
    result: TlTraceResult
    srs_covered: int | None = None
    srs_total: int | None = None
    brd_codes: list[str] = []
    srs_codes: list[str] = []


class TlRadarFinding(BaseModel):
    kind: str
    code: str
    requirement_id: uuid.UUID | None = None
    message: str


class TlImportanceCount(BaseModel):
    total: int = 0
    covered_green: int = 0


class TlTraceCard(BaseModel):
    """One card per test object."""

    test_object_id: uuid.UUID
    name: str
    initiatives: list[str] = []
    brd_count: int
    srs_count: int
    readiness: float | None = None
    by_importance: dict[str, TlImportanceCount] = {}
    test_types: dict[str, int] = {}
    radar_count: int = 0
    unacknowledged_sync: bool = False
    env: str | None = None


class TlContributingScope(BaseModel):
    id: uuid.UUID
    code: str
    name: str


class TlInitiativeSummary(BaseModel):
    initiative: str
    brd_count: int
    srs_count: int
    # share of the initiative's testable MUST requirements covered and green (None without MUST)
    readiness: float | None = None
    covered: int = 0  # testable requirements (BRD first) of the initiative that are covered
    must_total: int = 0


class TlTraceDetail(TlTraceCard):
    reference_env: str | None = None
    # the test suite names whose results count (see `TlTestObject.result_sources`)
    result_sources: list[str] = []
    initiative_summaries: list[TlInitiativeSummary] = []
    contributing_scopes: list[TlContributingScope] = []
    environments_available: list[str] = []
    documents: list[TlDocumentOut] = []
    last_sync: TlSyncOut | None = None
    requirements: list[TlTraceRequirement] = []
    radar: list[TlRadarFinding] = []
