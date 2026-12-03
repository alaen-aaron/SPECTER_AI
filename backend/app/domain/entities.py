"""
Domain entities.

Plain dataclasses with zero framework imports (no SQLAlchemy, no
Pydantic). These represent the business objects use-case services in
`application/` operate on; `infrastructure/db/models/` maps these to
actual ORM rows, but the two are intentionally decoupled — a domain
entity never knows it might be persisted in Postgres.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from uuid import UUID

from app.domain.value_objects import (
    AUTONOMOUS_TERMINAL_STATUSES,
    SCAN_CANCELLABLE_STATUSES,
    SCAN_TERMINAL_STATUSES,
    VALID_AUTONOMOUS_TRANSITIONS,
    VALID_PROJECT_TRANSITIONS,
    ActionCategory,
    AIOutputReviewStatus,
    AssetType,
    AuthorizationStatus,
    AutonomousRunStatus,
    EvidenceType,
    FindingStatus,
    GraphEdgeType,
    GraphNodeType,
    InvitationStatus,
    OrganizationRole,
    PlannedActionStatus,
    ProjectRole,
    ProjectState,
    ReportStatus,
    RiskScoreSource,
    ScanFailureKind,
    ScanStatus,
    ScheduleFrequency,
    ScheduleKind,
    Severity,
    TargetType,
    WorkflowStatus,
    WorkflowStepType,
)


@dataclass(slots=True)
class User:
    id: UUID
    email: str
    password_hash: str
    full_name: str | None
    is_active: bool
    created_at: datetime
    # H1: bumped on logout-all so every previously issued access token for this
    # user is rejected. Defaults to 0 so pre-H1 callers/tests are unaffected.
    token_version: int = 0


@dataclass(slots=True)
class Organization:
    id: UUID
    name: str
    created_at: datetime
    deleted_at: datetime | None = None

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None


@dataclass(slots=True)
class OrganizationMember:
    organization_id: UUID
    user_id: UUID
    role: OrganizationRole
    created_at: datetime


@dataclass(slots=True)
class OrganizationInvitation:
    """Schema-only per Milestone 2 scope — no email delivery, no accept flow yet."""

    id: UUID
    organization_id: UUID
    email: str
    role: OrganizationRole
    invited_by: UUID
    status: InvitationStatus
    created_at: datetime
    expires_at: datetime


@dataclass(slots=True)
class Project:
    id: UUID
    organization_id: UUID
    name: str
    description: str | None
    state: ProjectState
    tags: list[str]
    client_metadata: dict[str, str]
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def can_transition_to(self, new_state: ProjectState) -> bool:
        return new_state in VALID_PROJECT_TRANSITIONS.get(self.state, frozenset())


@dataclass(slots=True)
class ProjectMember:
    project_id: UUID
    user_id: UUID
    role: ProjectRole
    created_at: datetime


@dataclass(slots=True)
class Target:
    id: UUID
    project_id: UUID
    value: str
    target_type: TargetType
    in_scope: bool
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None


@dataclass(slots=True)
class AuthorizationRecord:
    id: UUID
    project_id: UUID
    client_name: str
    document_reference: str
    authorized_from: date
    authorized_to: date
    allowed_targets: list[str]
    approved_by: UUID
    status: AuthorizationStatus
    scope_notes: str | None
    evidence_pointer: str | None
    created_at: datetime

    def is_active_on(self, on_date: date) -> bool:
        """
        Whether this record grants authorization on the given date.

        This is the core temporal check behind Scope Guard (SRS §16.3):
        an authorization record outside its date range or explicitly
        revoked/expired never grants scan permission, regardless of its
        `status` field being stale.
        """
        if self.status != AuthorizationStatus.ACTIVE:
            return False
        return self.authorized_from <= on_date <= self.authorized_to


@dataclass(slots=True)
class Session:
    """A refresh-token session (SRS §16.1)."""

    id: UUID
    user_id: UUID
    refresh_token_hash: str
    user_agent: str | None
    ip_address: str | None
    expires_at: datetime
    created_at: datetime
    revoked_at: datetime | None = None

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    def is_valid_at(self, moment: datetime) -> bool:
        return not self.is_revoked and moment < self.expires_at


@dataclass(slots=True)
class AuditLogEntry:
    """SRS §16.5 — immutable, append-only."""

    id: UUID
    organization_id: UUID | None
    actor_id: UUID | None
    action: str
    target_type: str | None
    target_id: UUID | None
    ip_address: str | None
    created_at: datetime
    before_state: dict[str, object] = field(default_factory=dict)
    after_state: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class Scan:
    """
    A single scan execution (Milestone 3). One Scan = one plugin
    invocation against one or more targets within one project.

    `target_ids` and `plugin_config` aren't in the milestone spec's
    minimal field list but are required to actually know what to run —
    added as the "additional fields" the spec explicitly allows for.
    """

    id: UUID
    project_id: UUID
    initiated_by: UUID
    plugin: str
    status: ScanStatus
    target_ids: list[UUID]
    plugin_config: dict[str, object]
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    logs_path: str | None = None
    artifacts_path: str | None = None
    exit_code: int | None = None
    error_message: str | None = None

    # M7.4 Phase 4: failure classification on the Scan row, set by the
    # ExecutionEngine at fail time and used by autonomous recovery to
    # decide whether an action's dispatch may be retried.
    failure_kind: ScanFailureKind | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in SCAN_TERMINAL_STATUSES

    @property
    def is_cancellable(self) -> bool:
        return self.status in SCAN_CANCELLABLE_STATUSES


@dataclass(slots=True)
class ToolResult:
    """
    Normalized output from a single plugin invocation against a single
    target (Milestone 4A). One Scan may produce multiple ToolResults
    if it targets multiple hosts, but in the current architecture each
    scan invokes one plugin once, so typically one ToolResult per scan.
    """

    id: UUID
    scan_id: UUID
    plugin: str
    target: str
    normalized_payload: dict[str, object]
    raw_output_path: str | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class Asset:
    """
    A deduplicated discovered entity — host, subdomain, service,
    technology, or credential — tracked per-project with first/last
    seen timestamps and source scan lineage (SRS §2.3 FR-3.2).
    """

    id: UUID
    project_id: UUID
    asset_type: AssetType
    value: str
    first_seen: datetime
    last_seen: datetime
    in_scope: bool = True
    source_scan_id: UUID | None = None
    metadata: dict[str, object] = field(default_factory=dict)
    created_at: datetime | None = None
    # --- M7.3 Phase 2: canonical correlation identity (display value in
    # `value` is untouched; this is what cross-tool merging keys on).
    identity_key: str | None = None


@dataclass(slots=True)
class Finding:
    """
    A correlated, deduplicated finding derived from one or more
    ToolResults (SRS §5.2). Findings are tool-agnostic — the
    correlation engine merges multiple tool outputs into a single
    Finding via dedup_key.
    """

    id: UUID
    project_id: UUID
    title: str
    severity: Severity
    status: FindingStatus = FindingStatus.OPEN
    description: str | None = None
    asset_id: UUID | None = None
    cvss_score: float | None = None
    dedup_key: str = ""
    tool_result_ids: list[UUID] = field(default_factory=list)
    created_at: datetime | None = None
    # --- M7.3 Phase 2 foundation: cross-tool enrichment payload (Phase 3
    # populates it; schema/repository compatibility only at this stage).
    enrichment: dict[str, object] | None = None


@dataclass(slots=True)
class Evidence:
    """An immutable evidence artifact attached to a finding (SRS §2.9).
    Content-addressed: storage path is derived from content hash."""

    id: UUID
    finding_id: UUID
    evidence_type: EvidenceType
    storage_pointer: str
    content_hash: str
    collected_by: UUID
    collected_at: datetime
    filename: str | None = None
    file_size: int | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class Notification:
    """A project-scoped in-app notice for one current project member."""

    id: UUID
    project_id: UUID
    user_id: UUID
    event_id: UUID
    event_type: str
    title: str
    message: str
    resource_type: str
    resource_id: UUID
    created_at: datetime
    read_at: datetime | None = None


@dataclass(slots=True)
class AssetObservation:
    """
    M7.3 Phase 2 provenance record: one (ToolResult, Asset) sighting.

    Answers "why does SPECTER believe this asset exists?" without
    relying on `Asset.source_scan_id`, which is overwritten on every
    observation. Structured details only — never raw stdout.
    """

    id: UUID
    project_id: UUID
    asset_id: UUID
    tool_result_id: UUID
    scan_id: UUID
    plugin: str
    observed_at: datetime | None = None
    details: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class Report:
    id: UUID
    project_id: UUID
    title: str
    status: ReportStatus = ReportStatus.DRAFT
    created_at: datetime | None = None

    @property
    def is_final(self) -> bool:
        return self.status is ReportStatus.FINAL


@dataclass(slots=True)
class ReportVersion:
    id: UUID
    report_id: UUID
    version_number: int
    file_pointer: str
    is_redacted: bool
    generated_by: UUID
    generated_at: datetime
    created_at: datetime | None = None


@dataclass(slots=True)
class GraphNode:
    """A node in the project-scoped Knowledge Graph (SRS §15A)."""

    id: UUID
    project_id: UUID
    node_type: GraphNodeType
    source_table: str
    source_id: UUID
    label: str
    properties: dict[str, object] = field(default_factory=dict)
    created_at: datetime | None = None


@dataclass(slots=True)
class GraphEdge:
    """A directed, typed edge in the Knowledge Graph (SRS §15A)."""

    id: UUID
    project_id: UUID
    from_node_id: UUID
    to_node_id: UUID
    relationship_type: GraphEdgeType
    weight: float = 1.0
    properties: dict[str, object] = field(default_factory=dict)
    created_at: datetime | None = None


# --- Workflow (Phase 2/3) -------------------------------------------------


@dataclass(slots=True)
class Workflow:
    """
    A named, ordered chain of steps executed within a project.

    A Workflow is a DAG: each step declares its dependencies (step_ids
    it must wait for), and the executor topologically sorts before
    running. Cycles are rejected at validation time.
    """

    id: UUID
    project_id: UUID
    name: str
    description: str | None
    status: WorkflowStatus = WorkflowStatus.DRAFT
    created_by: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def is_executable(self) -> bool:
        return self.status is WorkflowStatus.ACTIVE


@dataclass(slots=True)
class WorkflowStep:
    """
    A single action within a Workflow DAG.

    Each step targets one plugin and optionally declares:
    - `depends_on`: list of WorkflowStep IDs that must complete first
    - `condition`: optional gate that must evaluate to True before this
      step runs (e.g., "only if previous step found open ports")
    """

    id: UUID
    workflow_id: UUID
    step_type: WorkflowStepType
    plugin: str
    name: str
    plugin_config: dict[str, object] = field(default_factory=dict)
    depends_on: list[UUID] = field(default_factory=list)
    condition: dict[str, object] | None = None
    timeout_seconds: int = 120
    max_retries: int = 0
    order: int = 0

    @property
    def has_condition(self) -> bool:
        return self.condition is not None


@dataclass(slots=True)
class WorkflowExecution:
    """
    A single run of a Workflow — analogous to a Scan being a single
    run of a plugin. Tracks overall status and start/end times.
    """

    id: UUID
    workflow_id: UUID
    project_id: UUID
    initiated_by: UUID
    status: ScanStatus = ScanStatus.QUEUED
    step_results: dict[str, dict[str, object]] = field(default_factory=dict)
    created_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error_message: str | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in SCAN_TERMINAL_STATUSES

    @property
    def is_cancellable(self) -> bool:
        return self.status in SCAN_CANCELLABLE_STATUSES


@dataclass(frozen=True, slots=True)
class CampaignScheduleConfig:
    """Frozen, validated definition of a CAMPAIGN schedule's autonomous run.

    Mirrors the interactive `CreateAutonomousRunRequest` bounds so a
    scheduled campaign can never exceed what an interactive one may
    request: 1..50 actions, 60..7200 seconds runtime. Fields are validated
    at schedule-creation time by `ScheduleService`; the object is stored
    as JSONB on the schedule row and deserialized back into this value
    object at fire time (malformed stored rows are a rejection, never a
    crash).
    """

    objective: str = ""
    max_actions: int = 20
    max_runtime_seconds: int = 1800

    def to_dict(self) -> dict[str, object]:
        return {
            "objective": self.objective,
            "max_actions": self.max_actions,
            "max_runtime_seconds": self.max_runtime_seconds,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> CampaignScheduleConfig:
        return cls(
            objective=str(data.get("objective") or ""),
            max_actions=int(str(data.get("max_actions", 20))),
            max_runtime_seconds=int(str(data.get("max_runtime_seconds", 1800))),
        )


@dataclass(slots=True)
class Schedule:
    """A recurring or one-shot trigger (Celery Beat).

    M7.5 Phase 3 — a schedule triggers either a Workflow execution
    (``kind == WORKFLOW``, ``workflow_id`` set) or an autonomous campaign
    (``kind == CAMPAIGN``, ``workflow_id`` NULL, ``campaign_config`` set).
    """

    id: UUID
    project_id: UUID
    workflow_id: UUID | None = None
    kind: ScheduleKind = ScheduleKind.WORKFLOW
    frequency: ScheduleFrequency = ScheduleFrequency.ONCE
    cron_expression: str | None = None
    is_active: bool = True
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None

    # M7.5 Phase 1: hard stop for the schedule. Once the clock passes
    # `expires_at` the schedule is permanently disabled — a repeated scan
    # trigger must have a bounded lifetime even if the admin forgets it.
    expires_at: datetime | None = None
    created_by: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    # M7.5 Phase 3: campaign-only configuration (None for workflow kind).
    campaign_config: CampaignScheduleConfig | None = None

    def is_expired(self, at: datetime) -> bool:
        return self.expires_at is not None and at > self.expires_at


# --- AI Decision Engine (Phase 4, SRS §8) -----------------------------------


@dataclass(slots=True)
class PlannedAction:
    """
    A planner-suggested action awaiting human review (SRS §8.4).

    The AI emits PlannedAction objects with status=pending_review;
    a human must approve via the API before anything is executed.
    This is a hard architectural boundary — no code path exists where
    an LLM response is deserialized directly into a Celery task.
    """

    id: UUID
    project_id: UUID
    action_type: str
    title: str
    description: str
    justification: str
    plugin: str | None = None
    target_ids: list[UUID] = field(default_factory=list)
    plugin_config: dict[str, object] = field(default_factory=dict)
    status: PlannedActionStatus = PlannedActionStatus.PENDING_REVIEW
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    rejection_reason: str | None = None
    expires_at: datetime | None = None
    created_by: UUID | None = None
    created_at: datetime | None = None
    # --- M7.2 (AI-driven planning & controlled execution) ---------------------
    objective: str | None = None
    expected_value: str | None = None
    risk_level: str | None = None
    scan_id: UUID | None = None

    @property
    def is_pending(self) -> bool:
        return self.status is PlannedActionStatus.PENDING_REVIEW

    @property
    def is_approvable(self) -> bool:
        return self.status is PlannedActionStatus.PENDING_REVIEW


@dataclass(slots=True)
class RiskScore:
    """
    Deterministic risk score for a Finding (SRS FR-7.3).

    base_score is computed (CVSS-derived + exposure context);
    ai_rationale is an explanation layer — the score itself is never
    solely an LLM hallucination.
    """

    id: UUID
    finding_id: UUID
    base_score: float
    exposure_modifier: float = 0.0
    ai_rationale: str | None = None
    review_status: AIOutputReviewStatus = AIOutputReviewStatus.AI_DRAFTED
    source: RiskScoreSource = RiskScoreSource.COMPUTED
    computed_at: datetime | None = None

    @property
    def effective_score(self) -> float:
        return self.base_score + self.exposure_modifier


@dataclass(slots=True)
class PromptTemplate:
    """
    Versioned prompt template (SRS §8.2).

    Stored in the repo with required context variables and expected
    output schema. Each template has a test fixture for regression testing.
    """

    id: UUID
    name: str
    version: int
    purpose: str
    template_text: str
    required_variables: list[str] = field(default_factory=list)
    expected_output_schema: dict[str, object] = field(default_factory=dict)
    is_active: bool = True
    created_at: datetime | None = None


@dataclass(slots=True)
class AIContextMemory:
    """
    Per-project retrieval store for AI context continuity (SRS §8).

    Stores prior findings, report text, and project state summaries
    so the AI has continuity across a multi-week engagement without
    re-sending the whole history each call.
    """

    id: UUID
    project_id: UUID
    memory_type: str
    content: str
    metadata: dict[str, object] = field(default_factory=dict)
    created_at: datetime | None = None


# --- Autonomous Orchestration (M7.4) ----------------------------------------


@dataclass(slots=True)
class AutonomousRun:
    """
    A durable autonomous scan session (M7.4).

    One AutonomousRun per project at a time; persists through crashes
    and restarts. The state machine controls the entire lifecycle from
    plan → approve → execute → observe → re-plan/completion.
    """

    id: UUID
    project_id: UUID
    initiated_by: UUID
    status: AutonomousRunStatus = AutonomousRunStatus.CREATED
    objective: str = ""
    max_actions: int = 20
    max_runtime_seconds: int = 1800
    current_cycle: int = 0
    actions_completed: int = 0
    approval_policy: str = "policy_based"
    started_at: datetime | None = None
    completed_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    error_message: str | None = None
    result_summary: dict[str, object] = field(default_factory=dict)
    created_at: datetime | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in AUTONOMOUS_TERMINAL_STATUSES

    @property
    def is_cancellable(self) -> bool:
        return self.status not in AUTONOMOUS_TERMINAL_STATUSES

    def can_transition_to(self, new_status: AutonomousRunStatus) -> bool:
        return new_status in VALID_AUTONOMOUS_TRANSITIONS.get(self.status, frozenset())


@dataclass(slots=True)
class AutonomousRunAction:
    """
    A single action within an autonomous run — proposed by the AI,
    reviewed by a human (or auto-approved per policy), then executed.

    Tracks the full lifecycle: proposal → decision → execution → result.
    """

    id: UUID
    run_id: UUID
    project_id: UUID
    cycle: int
    action_type: str
    plugin: str | None = None
    title: str = ""
    description: str = ""
    justification: str = ""
    plugin_config: dict[str, object] = field(default_factory=dict)
    target_ids: list[UUID] = field(default_factory=list)
    category: ActionCategory = ActionCategory.CATEGORY_0
    status: str = "proposed"
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    approval_mode: str | None = None
    planned_action_id: UUID | None = None
    rejection_reason: str | None = None
    scan_id: UUID | None = None
    result_summary: dict[str, object] = field(default_factory=dict)
    created_at: datetime | None = None

    # M7.4 Phase 4: how many times this action's scan dispatch has been
    # retried after a retryable (TRANSPORT) failure. Never exceeds the
    # run's max_retries_per_action budget (default 1).
    retry_count: int = 0


# --- Transactional outbox (M7.5 Phase 4-A) ----------------------------------


@dataclass(slots=True)
class OutboxEvent:
    """A durable, immutable lifecycle event (M7.5 Phase 4-A).

    Written inside the SAME transaction as the domain state change it
    describes, so the event and the change commit (or roll back) together.
    Observation-only: the outbox is never an alternate execution path, and
    Phase 4-A performs no delivery. Phase 4-B1 adds server-defaulted
    claim/lease fields so the delivery machinery can select and transition
    rows without the producers ever setting them (and without producer
    changes).

    ``payload`` is always produced by an explicit, whitelisted builder
    (``application/event_payloads.py``) — never an ORM/domain object dump —
    so credentials, secrets, and internal configuration can never leak
    into an event.
    """

    id: UUID
    event_type: str
    schema_version: int
    occurred_at: datetime
    payload: dict[str, object]
    organization_id: UUID | None = None
    project_id: UUID | None = None
    schedule_id: UUID | None = None
    autonomous_run_id: UUID | None = None
    created_at: datetime | None = None

    # --- M7.5 Phase 4-B1: delivery/claim fields ---------------------------
    # All server-defaulted at the DB layer (see EventOutboxModel): producers
    # NEVER set these, so existing producers need no changes. `available_after`
    # and `status`/`attempts`/`max_attempts` exist from insert time; the rest
    # are set by the delivery machinery as rows are claimed and settled.
    scan_id: UUID | None = None
    specversion: str = "1.0"
    available_after: datetime | None = None
    status: str = "pending"
    attempts: int = 0
    max_attempts: int = 10
    last_error: str | None = None
    next_retry_at: datetime | None = None
    delivered_at: datetime | None = None
