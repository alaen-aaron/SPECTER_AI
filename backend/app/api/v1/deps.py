"""
Dependency-injection wiring (SRS §10.1: FastAPI's `Depends()` graph IS
the DI container — see the Milestone 1 note on why no separate
container library is used).

Three tiers, each depending only on the tier below:
  1. Repository providers  — wrap a request-scoped DB session
  2. Service providers      — application-layer use cases, built from repos
  3. Auth/permission deps   — `get_current_user`, `require_org_role(...)`,
                              `require_project_role(...)`

Routers only ever import from tier 2 and 3 — they never construct a
repository or service directly.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.action_classifier import ActionClassificationPolicy
from app.application.action_validator import ActionProposalValidator

# AI Decision Engine services (Phase 4)
from app.application.ai_reporter_service import AIReporterService
from app.application.analyzer_service import AnalyzerService
from app.application.asset_service import AssetService
from app.application.attack_path_service import AttackPathService
from app.application.auth_service import CreateAccessTokenFn as AccessTokenFn
from app.application.auth_service import (
    LoginService,
    LogoutAllService,
    LogoutService,
    RefreshTokenService,
    RegisterUserService,
)
from app.application.authorization_service import AuthorizationRecordService
from app.application.autonomous_observation import ObservationIngestService
from app.application.autonomous_orchestrator import AutonomousOrchestrator
from app.application.autonomous_recovery import AutonomousRecoveryService
from app.application.autonomous_service import AutonomousService
from app.application.context_memory_service import ContextMemoryService
from app.application.evidence_service import EvidenceService
from app.application.executive_intelligence_service import ExecutiveIntelligenceService
from app.application.explainer_service import ExplainerService
from app.application.finding_service import FindingService
from app.application.graph_projector import GraphProjector
from app.application.graph_service import GraphService
from app.application.historical_intelligence_service import HistoricalIntelligenceService
from app.application.impact_analysis_service import ImpactAnalysisService
from app.application.notification_service import NotificationService
from app.application.organization_service import OrganizationService
from app.application.outbox_service import OutboxService
from app.application.planner_service import PlannerService
from app.application.project_service import ProjectService
from app.application.prompt_library_service import PromptLibraryService
from app.application.report_service import ReportService
from app.application.risk_engine_service import RiskEngineService
from app.application.scan_service import ScanService, ScanTaskDispatcher
from app.application.schedule_service import ScheduleService
from app.application.scope_guard_service import ScopeGuardService
from app.application.target_service import TargetService
from app.application.workflow_service import WorkflowService, WorkflowTaskDispatcher
from app.core.config import Settings, get_settings
from app.domain.entities import OrganizationMember, ProjectMember, User
from app.domain.exceptions import (
    AutonomousRunNotFoundError,
    FindingNotFoundError,
    InsufficientPermissionError,
    NotAProjectMemberError,
    PlannedActionNotFoundError,
    WorkflowExecutionNotFoundError,
    WorkflowStepNotFoundError,
)
from app.domain.value_objects import (
    ORGANIZATION_ADMIN_ROLES,
    OrganizationRole,
    ProjectRole,
)
from app.infrastructure.celery_app.dispatcher import (
    AfterCommitScanTaskDispatcher,
    CeleryScanTaskDispatcher,
    CeleryWorkflowTaskDispatcher,
)
from app.infrastructure.db.repositories.ai_context_memory_repository import (
    SqlAlchemyAIContextMemoryRepository,
)
from app.infrastructure.db.repositories.asset_repository import SqlAlchemyAssetRepository
from app.infrastructure.db.repositories.audit_log_repository import SqlAlchemyAuditLogRepository
from app.infrastructure.db.repositories.authorization_repository import (
    SqlAlchemyAuthorizationRecordRepository,
)
from app.infrastructure.db.repositories.autonomous_run_action_repository import (
    SqlAlchemyAutonomousRunActionRepository,
)
from app.infrastructure.db.repositories.autonomous_run_repository import (
    SqlAlchemyAutonomousRunRepository,
)
from app.infrastructure.db.repositories.event_outbox_repository import (
    SqlAlchemyOutboxEventRepository,
)
from app.infrastructure.db.repositories.evidence_repository import (
    SqlAlchemyEvidenceRepository,
)
from app.infrastructure.db.repositories.finding_repository import SqlAlchemyFindingRepository
from app.infrastructure.db.repositories.graph_repository import SqlAlchemyGraphRepository
from app.infrastructure.db.repositories.identity_repository import (
    SqlAlchemySessionRepository,
    SqlAlchemyUserRepository,
)
from app.infrastructure.db.repositories.notification_repository import (
    SqlAlchemyNotificationRepository,
)
from app.infrastructure.db.repositories.organization_repository import (
    SqlAlchemyOrganizationRepository,
)

# AI Decision Engine repositories (Phase 4)
from app.infrastructure.db.repositories.planned_action_repository import (
    SqlAlchemyPlannedActionRepository,
)
from app.infrastructure.db.repositories.project_repository import SqlAlchemyProjectRepository
from app.infrastructure.db.repositories.prompt_template_repository import (
    SqlAlchemyPromptTemplateRepository,
)
from app.infrastructure.db.repositories.report_repository import (
    SqlAlchemyReportRepository,
    SqlAlchemyReportVersionRepository,
)
from app.infrastructure.db.repositories.risk_score_repository import SqlAlchemyRiskScoreRepository
from app.infrastructure.db.repositories.scan_repository import SqlAlchemyScanRepository
from app.infrastructure.db.repositories.target_repository import SqlAlchemyTargetRepository
from app.infrastructure.db.repositories.tool_result_repository import (
    SqlAlchemyToolResultRepository,
)
from app.infrastructure.db.repositories.workflow_repository import (
    SqlAlchemyScheduleRepository,
    SqlAlchemyWorkflowExecutionRepository,
    SqlAlchemyWorkflowRepository,
    SqlAlchemyWorkflowStepRepository,
)
from app.infrastructure.db.session import get_db_session
from app.infrastructure.security.jwt import (
    InvalidAccessTokenError,
    create_access_token,
    decode_access_token,
)
from app.infrastructure.security.password_hasher import hash_password, verify_password
from app.infrastructure.security.tokens import generate_refresh_token, hash_refresh_token
from app.plugins.manager import PluginManager
from app.plugins.registry import PluginRegistry
from app.plugins.registry import registry as plugin_registry

# --- Tier 1: repositories ----------------------------------------------------


def get_user_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyUserRepository:
    return SqlAlchemyUserRepository(session)


def get_session_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemySessionRepository:
    return SqlAlchemySessionRepository(session)


def get_organization_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyOrganizationRepository:
    return SqlAlchemyOrganizationRepository(session)


def get_project_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyProjectRepository:
    return SqlAlchemyProjectRepository(session)


def get_target_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyTargetRepository:
    return SqlAlchemyTargetRepository(session)


def get_authorization_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyAuthorizationRecordRepository:
    return SqlAlchemyAuthorizationRecordRepository(session)


def get_audit_log_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyAuditLogRepository:
    return SqlAlchemyAuditLogRepository(session)


def get_scan_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyScanRepository:
    return SqlAlchemyScanRepository(session)


def get_tool_result_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyToolResultRepository:
    return SqlAlchemyToolResultRepository(session)


def get_asset_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyAssetRepository:
    return SqlAlchemyAssetRepository(session)


def get_finding_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyFindingRepository:
    return SqlAlchemyFindingRepository(session)


def get_evidence_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyEvidenceRepository:
    return SqlAlchemyEvidenceRepository(session)


def get_report_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyReportRepository:
    return SqlAlchemyReportRepository(session)


def get_report_version_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyReportVersionRepository:
    return SqlAlchemyReportVersionRepository(session)


def get_graph_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyGraphRepository:
    return SqlAlchemyGraphRepository(session)


def get_workflow_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyWorkflowRepository:
    return SqlAlchemyWorkflowRepository(session)


def get_workflow_step_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyWorkflowStepRepository:
    return SqlAlchemyWorkflowStepRepository(session)


def get_workflow_execution_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyWorkflowExecutionRepository:
    return SqlAlchemyWorkflowExecutionRepository(session)


def get_schedule_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyScheduleRepository:
    return SqlAlchemyScheduleRepository(session)


def get_outbox_event_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyOutboxEventRepository:
    return SqlAlchemyOutboxEventRepository(session)


def get_outbox_service(
    repo: SqlAlchemyOutboxEventRepository = Depends(get_outbox_event_repository),
) -> OutboxService:
    return OutboxService(repo)


def get_notification_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyNotificationRepository:
    return SqlAlchemyNotificationRepository(session)


def get_notification_service(
    repo: SqlAlchemyNotificationRepository = Depends(get_notification_repository),
) -> NotificationService:
    return NotificationService(repo)


# --- Tier 2: application services --------------------------------------------


def get_register_service(
    user_repo: SqlAlchemyUserRepository = Depends(get_user_repository),
) -> RegisterUserService:
    return RegisterUserService(user_repo, hash_password)


def _make_access_token_factory(settings: Settings) -> AccessTokenFn:
    """Build the `create_access_token` seam bound to this request's settings.

    A named factory rather than a lambda: it keeps the injected callable's
    `(user_id, token_version)` signature explicit for mypy, and keeps
    `token_version` flowing from the user row so a token minted after a
    logout-all bump is valid while pre-bump tokens are not.
    """

    def _factory(user_id: UUID, token_version: int = 0) -> str:
        return create_access_token(user_id, settings, token_version=token_version)

    return _factory


def get_login_service(
    user_repo: SqlAlchemyUserRepository = Depends(get_user_repository),
    session_repo: SqlAlchemySessionRepository = Depends(get_session_repository),
    settings: Settings = Depends(get_settings),
) -> LoginService:
    return LoginService(
        user_repository=user_repo,
        session_repository=session_repo,
        verify_password=verify_password,
        create_access_token=_make_access_token_factory(settings),
        generate_refresh_token=generate_refresh_token,
        hash_refresh_token=hash_refresh_token,
    )


def get_refresh_service(
    user_repo: SqlAlchemyUserRepository = Depends(get_user_repository),
    session_repo: SqlAlchemySessionRepository = Depends(get_session_repository),
    settings: Settings = Depends(get_settings),
) -> RefreshTokenService:
    return RefreshTokenService(
        user_repository=user_repo,
        session_repository=session_repo,
        create_access_token=_make_access_token_factory(settings),
        generate_refresh_token=generate_refresh_token,
        hash_refresh_token=hash_refresh_token,
    )


def get_logout_service(
    session_repo: SqlAlchemySessionRepository = Depends(get_session_repository),
) -> LogoutService:
    return LogoutService(session_repo, hash_refresh_token)


def get_logout_all_service(
    session_repo: SqlAlchemySessionRepository = Depends(get_session_repository),
    user_repo: SqlAlchemyUserRepository = Depends(get_user_repository),
) -> LogoutAllService:
    # H1: the user repository is required so logout-all also bumps
    # users.token_version, invalidating already-issued access tokens.
    return LogoutAllService(session_repo, user_repo)


def get_organization_service(
    org_repo: SqlAlchemyOrganizationRepository = Depends(get_organization_repository),
) -> OrganizationService:
    return OrganizationService(org_repo)


def get_project_service(
    project_repo: SqlAlchemyProjectRepository = Depends(get_project_repository),
    auth_repo: SqlAlchemyAuthorizationRecordRepository = Depends(get_authorization_repository),
) -> ProjectService:
    return ProjectService(project_repo, auth_repo)


def get_target_service(
    target_repo: SqlAlchemyTargetRepository = Depends(get_target_repository),
) -> TargetService:
    return TargetService(target_repo)


def get_authorization_record_service(
    auth_repo: SqlAlchemyAuthorizationRecordRepository = Depends(get_authorization_repository),
) -> AuthorizationRecordService:
    return AuthorizationRecordService(auth_repo)


def get_scope_guard_service(
    project_repo: SqlAlchemyProjectRepository = Depends(get_project_repository),
    target_repo: SqlAlchemyTargetRepository = Depends(get_target_repository),
    auth_repo: SqlAlchemyAuthorizationRecordRepository = Depends(get_authorization_repository),
) -> ScopeGuardService:
    return ScopeGuardService(project_repo, target_repo, auth_repo)


def get_plugin_manager() -> PluginManager:
    """
    Ensures built-in plugins are registered (idempotent — `builtin.py`
    just re-registers the same names if imported more than once) before
    handing out a `PluginManager` bound to the process-wide registry.
    """
    import app.plugins.builtin  # noqa: F401 - side-effect import

    return PluginManager(plugin_registry)


def get_plugin_registry() -> PluginRegistry:
    """
    Returns the process-wide plugin registry.
    Ensures built-in plugins are registered first.
    """
    import app.plugins.builtin  # noqa: F401 - side-effect import

    return plugin_registry


def get_scan_task_dispatcher() -> ScanTaskDispatcher:
    # M7.4 Phase 3 (§18): buffer dispatch until get_db_session commits the
    # request transaction, so the worker can never miss a not-yet-committed scan.
    return AfterCommitScanTaskDispatcher(inner=CeleryScanTaskDispatcher())


def get_scan_service(
    scan_repo: SqlAlchemyScanRepository = Depends(get_scan_repository),
    scope_guard: ScopeGuardService = Depends(get_scope_guard_service),
    plugin_manager: PluginManager = Depends(get_plugin_manager),
    dispatcher: ScanTaskDispatcher = Depends(get_scan_task_dispatcher),
) -> ScanService:
    return ScanService(scan_repo, scope_guard, plugin_manager, dispatcher)


def get_asset_service(
    asset_repo: SqlAlchemyAssetRepository = Depends(get_asset_repository),
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
) -> AssetService:
    return AssetService(asset_repo, GraphService(graph_repo))


def get_finding_service(
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    asset_repo: SqlAlchemyAssetRepository = Depends(get_asset_repository),
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
) -> FindingService:
    return FindingService(finding_repo, asset_repo, GraphService(graph_repo))


def get_evidence_service(
    evidence_repo: SqlAlchemyEvidenceRepository = Depends(get_evidence_repository),
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    settings: Settings = Depends(get_settings),
) -> EvidenceService:
    from app.infrastructure.storage.evidence_store import EvidenceStore

    store = EvidenceStore(str(settings.SCAN_ARTIFACTS_DIR))
    return EvidenceService(evidence_repo, store, finding_repo)


def get_report_service(
    report_repo: SqlAlchemyReportRepository = Depends(get_report_repository),
    report_version_repo: SqlAlchemyReportVersionRepository = Depends(get_report_version_repository),
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    asset_repo: SqlAlchemyAssetRepository = Depends(get_asset_repository),
    scan_repo: SqlAlchemyScanRepository = Depends(get_scan_repository),
    target_repo: SqlAlchemyTargetRepository = Depends(get_target_repository),
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
    evidence_repo: SqlAlchemyEvidenceRepository = Depends(get_evidence_repository),
    settings: Settings = Depends(get_settings),
) -> ReportService:
    return ReportService(
        report_repository=report_repo,
        report_version_repository=report_version_repo,
        finding_repository=finding_repo,
        artifacts_dir=str(settings.SCAN_ARTIFACTS_DIR),
        asset_repository=asset_repo,
        scan_repository=scan_repo,
        target_repository=target_repo,
        graph_repository=graph_repo,
        evidence_repository=evidence_repo,
    )


def get_graph_service(
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
) -> GraphService:
    return GraphService(graph_repo)


def get_graph_projector(
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
    asset_repo: SqlAlchemyAssetRepository = Depends(get_asset_repository),
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    evidence_repo: SqlAlchemyEvidenceRepository = Depends(get_evidence_repository),
) -> GraphProjector:
    return GraphProjector(graph_repo, asset_repo, finding_repo, evidence_repo)


def get_workflow_task_dispatcher() -> WorkflowTaskDispatcher:
    return CeleryWorkflowTaskDispatcher()


def get_workflow_service(
    workflow_repo: SqlAlchemyWorkflowRepository = Depends(get_workflow_repository),
    step_repo: SqlAlchemyWorkflowStepRepository = Depends(get_workflow_step_repository),
    execution_repo: SqlAlchemyWorkflowExecutionRepository = Depends(
        get_workflow_execution_repository
    ),
    dispatcher: WorkflowTaskDispatcher = Depends(get_workflow_task_dispatcher),
) -> WorkflowService:
    return WorkflowService(workflow_repo, step_repo, execution_repo, dispatcher)


def get_schedule_service(
    schedule_repo: SqlAlchemyScheduleRepository = Depends(get_schedule_repository),
    workflow_repo: SqlAlchemyWorkflowRepository = Depends(get_workflow_repository),
) -> ScheduleService:
    return ScheduleService(schedule_repo, workflow_repo)


# --- Tier 2: AI Decision Engine services (Phase 4) --------------------------


def get_planned_action_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyPlannedActionRepository:
    return SqlAlchemyPlannedActionRepository(session)


def get_risk_score_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyRiskScoreRepository:
    return SqlAlchemyRiskScoreRepository(session)


def get_prompt_template_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyPromptTemplateRepository:
    return SqlAlchemyPromptTemplateRepository(session)


def get_ai_context_memory_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyAIContextMemoryRepository:
    return SqlAlchemyAIContextMemoryRepository(session)


def get_action_proposal_validator(
    scope_guard: ScopeGuardService = Depends(get_scope_guard_service),
    plugin_policy: PluginManager = Depends(get_plugin_manager),
    plugin_lookup: PluginRegistry = Depends(get_plugin_registry),
    target_repo: SqlAlchemyTargetRepository = Depends(get_target_repository),
    action_repo: SqlAlchemyPlannedActionRepository = Depends(get_planned_action_repository),
    settings: Settings = Depends(get_settings),
) -> ActionProposalValidator:
    """
    M7.2 deterministic gate between AI proposals and execution. Reads the
    M7.1 executor configuration read-only (mode reporting only) — it can
    never alter isolation, allow-lists, or executor settings.
    """
    return ActionProposalValidator(
        policy_validator=plugin_policy,
        plugin_lookup=plugin_lookup,
        target_repository=target_repo,
        action_repository=action_repo,
        scope_guard=scope_guard,
        executor_enabled=settings.EXECUTOR_ENABLED,
        executor_image=settings.EXECUTOR_IMAGE,
    )


def get_planner_service(
    action_repo: SqlAlchemyPlannedActionRepository = Depends(get_planned_action_repository),
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    asset_repo: SqlAlchemyAssetRepository = Depends(get_asset_repository),
    context_memory_repo: SqlAlchemyAIContextMemoryRepository = Depends(
        get_ai_context_memory_repository
    ),
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
    target_repo: SqlAlchemyTargetRepository = Depends(get_target_repository),
    project_repo: SqlAlchemyProjectRepository = Depends(get_project_repository),
    audit_repo: SqlAlchemyAuditLogRepository = Depends(get_audit_log_repository),
    validator: ActionProposalValidator = Depends(get_action_proposal_validator),
) -> PlannerService:
    planner = PlannerService(
        planned_action_repo=action_repo,
        finding_repo=finding_repo,
        asset_repo=asset_repo,
        context_memory_repo=context_memory_repo,
        graph_repo=graph_repo,
        target_repo=target_repo,
        project_repo=project_repo,
        audit_repo=audit_repo,
    )
    planner.set_validator(validator)
    return planner


def get_analyzer_service(
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
) -> AnalyzerService:
    return AnalyzerService(finding_repo=finding_repo, graph_repo=graph_repo)


def get_risk_engine_service(
    risk_score_repo: SqlAlchemyRiskScoreRepository = Depends(get_risk_score_repository),
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
) -> RiskEngineService:
    return RiskEngineService(
        risk_score_repo=risk_score_repo,
        finding_repo=finding_repo,
    )


def get_explainer_service(
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
) -> ExplainerService:
    return ExplainerService(finding_repo=finding_repo, graph_repo=graph_repo)


def get_ai_reporter_service(
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    report_repo: SqlAlchemyReportRepository = Depends(get_report_repository),
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
) -> AIReporterService:
    return AIReporterService(
        finding_repo=finding_repo,
        report_repo=report_repo,
        graph_repo=graph_repo,
    )


def get_context_memory_service(
    memory_repo: SqlAlchemyAIContextMemoryRepository = Depends(get_ai_context_memory_repository),
) -> ContextMemoryService:
    return ContextMemoryService(memory_repo=memory_repo)


def get_prompt_library_service(
    template_repo: SqlAlchemyPromptTemplateRepository = Depends(get_prompt_template_repository),
) -> PromptLibraryService:
    return PromptLibraryService(template_repo=template_repo)


# --- Intelligence Services (Milestone 4.5) ---------------------------------


def get_attack_path_service(
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
) -> AttackPathService:
    return AttackPathService(graph_repo=graph_repo)


def get_impact_analysis_service(
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    evidence_repo: SqlAlchemyEvidenceRepository = Depends(get_evidence_repository),
    asset_repo: SqlAlchemyAssetRepository = Depends(get_asset_repository),
) -> ImpactAnalysisService:
    return ImpactAnalysisService(
        graph_repo=graph_repo,
        finding_repo=finding_repo,
        evidence_repo=evidence_repo,
        asset_repo=asset_repo,
    )


def get_historical_intelligence_service(
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
    asset_repo: SqlAlchemyAssetRepository = Depends(get_asset_repository),
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    scan_repo: SqlAlchemyScanRepository = Depends(get_scan_repository),
) -> HistoricalIntelligenceService:
    return HistoricalIntelligenceService(
        graph_repo=graph_repo,
        asset_repo=asset_repo,
        finding_repo=finding_repo,
        scan_repo=scan_repo,
    )


def get_executive_intelligence_service(
    graph_repo: SqlAlchemyGraphRepository = Depends(get_graph_repository),
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    asset_repo: SqlAlchemyAssetRepository = Depends(get_asset_repository),
    scan_repo: SqlAlchemyScanRepository = Depends(get_scan_repository),
) -> ExecutiveIntelligenceService:
    return ExecutiveIntelligenceService(
        graph_repo=graph_repo,
        finding_repo=finding_repo,
        asset_repo=asset_repo,
        scan_repo=scan_repo,
    )


# --- Workflow Suggestion Service (Milestone 5) --------------------------------
#
# H1: the `get_workflow_suggestion_service` provider that used to live here was
# REMOVED. It was referenced by no router, and it constructed three
# repositories with `session=None`:
#
#     finding_repo=SqlAlchemyFindingRepository(None),
#
# `WorkflowSuggestionService.recommend_workflows` immediately calls
# `finding_repo.list_for_project(...)` / `asset_repo.list_for_project(...)`,
# so wiring this provider would have raised
# `AttributeError: 'NoneType' object has no attribute 'execute'` on the first
# request — a latent 500 hidden behind dead code.
#
# `app/application/workflow_suggestion_service.py` is intentionally KEPT: it is
# a pure application-layer component with no HTTP surface. If it is ever wired
# to the API, give it a real request-scoped session via `Depends(get_db_session)`
# rather than reproducing the `None` construction.


# --- Tier 3: authentication + RBAC --------------------------------------------

_bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_settings),
    user_repo: SqlAlchemyUserRepository = Depends(get_user_repository),
) -> User:
    """
    Decodes the bearer access token and loads the current user.

    Deliberately raises a plain `HTTPException`, not a `DomainError`:
    "malformed/missing bearer token" is a transport-layer concern, not
    a business rule, so it doesn't belong in `domain/exceptions.py`.
    """
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        payload = decode_access_token(credentials.credentials, settings)
    except InvalidAccessTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user = await user_repo.get_by_id(UUID(payload.sub))
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # H1: reject tokens minted before a logout-all bumped token_version, so
    # "log out all devices" terminates live access tokens, not just refresh
    # tokens. Compared against the row already loaded above, so no extra query.
    if payload.ver != user.token_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token has been revoked.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_org_role(
    *allowed_roles: OrganizationRole,
) -> Callable[..., Awaitable[OrganizationMember]]:
    """
    Dependency factory: returns a dependency that (a) requires the
    caller to be a member of `organization_id` (bound from the route's
    path parameter of the same name) and (b) requires their role to be
    one of `allowed_roles`. Raises `NotAnOrganizationMemberError` /
    `InsufficientPermissionError` (mapped to 403 by the error handler)
    on failure — enforced server-side per SRS §16.2, never trusting a
    frontend role display.
    """

    async def _checker(
        organization_id: UUID,
        current_user: User = Depends(get_current_user),
        org_service: OrganizationService = Depends(get_organization_service),
    ) -> OrganizationMember:
        member = await org_service.require_member(organization_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(tuple(r.value for r in allowed_roles))
        return member

    return _checker


def require_project_role(
    *allowed_roles: ProjectRole,
) -> Callable[..., Awaitable[ProjectMember]]:
    """Project-scoped equivalent of `require_org_role` (FR-1.5: roles are
    scoped per-project, independently of the user's organization role)."""

    async def _checker(
        project_id: UUID,
        current_user: User = Depends(get_current_user),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        member = await project_service.require_member(project_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(tuple(r.value for r in allowed_roles))
        return member

    return _checker


def require_project_role_for_target(
    *allowed_roles: ProjectRole,
) -> Callable[..., Awaitable[ProjectMember]]:
    """
    Permission dependency for routes keyed by `target_id` alone (no
    `{project_id}` path segment to bind `require_project_role` to
    directly). Resolves the target's owning project first, then applies
    the exact same membership + role check — a target's permissions
    are always its project's permissions, never a separate RBAC layer.
    """

    async def _checker(
        target_id: UUID,
        current_user: User = Depends(get_current_user),
        target_service: TargetService = Depends(get_target_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        target = await target_service.get(target_id)
        member = await project_service.require_member(target.project_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(tuple(r.value for r in allowed_roles))
        return member

    return _checker


# --- Autonomous run-scoped authorization (M7.5 Phase 2) ---------------------


def require_project_role_for_run(
    *allowed_roles: ProjectRole,
) -> Callable[..., Awaitable[ProjectMember]]:
    """M7.5 Phase 2 — resource-first authorization for AutonomousRun routes.

    Loads the AutonomousRun by ``run_id`` (extracted from the path) and
    authorizes the caller against the run's *owning project*.  The
    caller-supplied ``?project_id=`` query parameter is never consulted —
    the run itself is authoritative.

    Mirrors ``require_project_role`` semantics: only project membership
    (no org-admin bypass) and the same optional role gate.
    """

    async def _checker(
        run_id: UUID,
        current_user: User = Depends(get_current_user),
        autonomous_service: AutonomousService = Depends(get_autonomous_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        run = await autonomous_service.get(run_id)
        member = await project_service.require_member(run.project_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(tuple(r.value for r in allowed_roles))
        return member

    return _checker


def require_project_role_for_action(
    *allowed_roles: ProjectRole,
) -> Callable[..., Awaitable[ProjectMember]]:
    """M7.5 Phase 2 — resource-first authorization for action routes.

    Loads the AutonomousRunAction by ``action_id``, then loads the parent
    AutonomousRun and verifies ``action.project_id == run.project_id``
    (defense-in-depth).  Authorizes against the run's project — action
    authorization is never independent of its parent run.
    """

    async def _checker(
        action_id: UUID,
        current_user: User = Depends(get_current_user),
        action_repo: SqlAlchemyAutonomousRunActionRepository = Depends(
            get_autonomous_action_repository
        ),
        autonomous_service: AutonomousService = Depends(get_autonomous_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        action = await action_repo.get(action_id)
        if action is None:
            raise PlannedActionNotFoundError(action_id)
        # Defense-in-depth: verify the action's denormalized project_id
        # matches the parent run's authoritative project_id.
        run = await autonomous_service.get(action.run_id)
        if run.project_id != action.project_id:
            raise AutonomousRunNotFoundError(action_id)
        member = await project_service.require_member(run.project_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(tuple(r.value for r in allowed_roles))
        return member

    return _checker


_SCAN_CAPABLE_PROJECT_ROLES = frozenset(
    {ProjectRole.OWNER, ProjectRole.ADMIN, ProjectRole.LEAD_TESTER, ProjectRole.TESTER}
)


async def _check_scan_launch_permission(
    project_id: UUID,
    current_user: User,
    project_service: ProjectService,
    org_service: OrganizationService,
) -> ProjectMember | OrganizationMember:
    """
    Shared logic behind both `require_scan_launch_permission` (routes
    keyed by `{project_id}`) and `require_scan_permission_for_scan`
    (routes keyed by `{scan_id}` alone, e.g. cancel) — one place decides
    what "authorized to launch/cancel a scan" means (Milestone 3 spec:
    "Only: Project Owner, Organization Admin, Authorized Users").

    "Authorized Users" is read as: any project member whose role does
    testing work (Owner/Admin/Lead Tester/Tester) — Read-Only and
    Client Viewer cannot launch or cancel scans. An organization
    Owner/Admin is also allowed even without explicit project
    membership, given org-level oversight responsibility.
    """
    try:
        project_member = await project_service.require_member(project_id, current_user.id)
    except NotAProjectMemberError:
        project_member = None

    if project_member is not None and project_member.role in _SCAN_CAPABLE_PROJECT_ROLES:
        return project_member

    project = await project_service.get(project_id)
    org_member = await org_service.get_member_or_none(project.organization_id, current_user.id)
    if org_member is not None and org_member.role in ORGANIZATION_ADMIN_ROLES:
        return org_member

    raise InsufficientPermissionError(
        (
            "project:owner",
            "project:admin",
            "project:lead_tester",
            "project:tester",
            "org:owner",
            "org:admin",
        )
    )


def require_scan_launch_permission() -> (
    Callable[..., Awaitable[ProjectMember | OrganizationMember]]
):
    """For routes with a `{project_id}` path segment (launching a scan)."""

    async def _checker(
        project_id: UUID,
        current_user: User = Depends(get_current_user),
        project_service: ProjectService = Depends(get_project_service),
        org_service: OrganizationService = Depends(get_organization_service),
    ) -> ProjectMember | OrganizationMember:
        return await _check_scan_launch_permission(
            project_id, current_user, project_service, org_service
        )

    return _checker


def require_scan_permission_for_scan() -> (
    Callable[..., Awaitable[ProjectMember | OrganizationMember]]
):
    """
    For routes keyed by `{scan_id}` alone (get/cancel a single scan) —
    resolves the scan's owning project first, then applies the exact
    same permission rule as launching one. A scan's permissions are
    always its project's permissions, never a separate RBAC layer —
    the same principle Milestone 2 established for
    `require_project_role_for_target`.
    """

    async def _checker(
        scan_id: UUID,
        current_user: User = Depends(get_current_user),
        scan_service: ScanService = Depends(get_scan_service),
        project_service: ProjectService = Depends(get_project_service),
        org_service: OrganizationService = Depends(get_organization_service),
    ) -> ProjectMember | OrganizationMember:
        scan = await scan_service.get(scan_id)
        return await _check_scan_launch_permission(
            scan.project_id, current_user, project_service, org_service
        )

    return _checker


def require_scan_view_permission() -> Callable[..., Awaitable[ProjectMember]]:
    """For `GET /scans/{scan_id}` — any project member may view a scan,
    unlike launching/cancelling one, which needs `_SCAN_CAPABLE_PROJECT_ROLES`."""

    async def _checker(
        scan_id: UUID,
        current_user: User = Depends(get_current_user),
        scan_service: ScanService = Depends(get_scan_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        scan = await scan_service.get(scan_id)
        return await project_service.require_member(scan.project_id, current_user.id)

    return _checker


def require_workflow_execution_permission() -> (
    Callable[..., Awaitable[ProjectMember | OrganizationMember]]
):
    """
    M7.5 Phase 1 — permission for triggering workflow execution.

    The workflow's owning project is resolved SERVER-SIDE from the
    `workflow_id` (never from a caller-supplied `?project_id=` query
    param), then the exact scan-launch rule is applied: only project
    members whose role does testing work (Owner/Admin/Lead Tester/Tester)
    plus org Owner/Admin may execute a workflow — because a workflow
    executes scans. Read-Only and Client Viewer members can view, build,
    and activate workflows but cannot launch them.
    """

    async def _checker(
        workflow_id: UUID,
        current_user: User = Depends(get_current_user),
        workflow_service: WorkflowService = Depends(get_workflow_service),
        project_service: ProjectService = Depends(get_project_service),
        org_service: OrganizationService = Depends(get_organization_service),
    ) -> ProjectMember | OrganizationMember:
        workflow = await workflow_service.get(workflow_id)
        return await _check_scan_launch_permission(
            workflow.project_id, current_user, project_service, org_service
        )

    return _checker


def require_workflow_execution_permission_for_execution() -> (
    Callable[..., Awaitable[ProjectMember | OrganizationMember]]
):
    """
    Execution-control twin of `require_workflow_execution_permission`,
    for routes keyed by `execution_id` (cancel). Resolves the owning
    project from the WorkflowExecution row, then applies the same
    scan-launch rule.
    """

    async def _checker(
        execution_id: UUID,
        current_user: User = Depends(get_current_user),
        workflow_service: WorkflowService = Depends(get_workflow_service),
        project_service: ProjectService = Depends(get_project_service),
        org_service: OrganizationService = Depends(get_organization_service),
    ) -> ProjectMember | OrganizationMember:
        execution = await workflow_service.get_execution(execution_id)
        return await _check_scan_launch_permission(
            execution.project_id, current_user, project_service, org_service
        )

    return _checker


def require_schedule_permission() -> Callable[..., Awaitable[ProjectMember | OrganizationMember]]:
    """
    M7.5 Phase 1 — creating or mutating a schedule is an execution-control
    action (every fire launches a workflow that runs scans), so it uses the
    scan-launch rule. The owning project is resolved server-side from the
    schedule row.
    """

    async def _checker(
        schedule_id: UUID,
        current_user: User = Depends(get_current_user),
        schedule_service: ScheduleService = Depends(get_schedule_service),
        project_service: ProjectService = Depends(get_project_service),
        org_service: OrganizationService = Depends(get_organization_service),
    ) -> ProjectMember | OrganizationMember:
        schedule = await schedule_service.get(schedule_id)
        return await _check_scan_launch_permission(
            schedule.project_id, current_user, project_service, org_service
        )

    return _checker


def require_project_role_for_schedule(
    *allowed_roles: ProjectRole,
) -> Callable[..., Awaitable[ProjectMember]]:
    """M7.5 Phase 3 — resource-first authorization for Schedule read/mutation.

    Loads the Schedule by ``schedule_id`` (extracted from the path) and
    authorizes the caller against the schedule's owning project. The
    caller-supplied ``?project_id=`` query parameter is never consulted —
    the schedule resource is authoritative.

    Mirrors ``require_project_role`` semantics: only project membership
    (no org-admin bypass) and the same optional role gate.
    """

    async def _checker(
        schedule_id: UUID,
        current_user: User = Depends(get_current_user),
        schedule_service: ScheduleService = Depends(get_schedule_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        schedule = await schedule_service.get(schedule_id)
        member = await project_service.require_member(schedule.project_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(tuple(r.value for r in allowed_roles))
        return member

    return _checker


def require_project_role_for_asset(
    *allowed_roles: ProjectRole,
) -> Callable[..., Awaitable[ProjectMember]]:
    """Permission dependency for routes keyed by `asset_id` alone."""

    async def _checker(
        asset_id: UUID,
        current_user: User = Depends(get_current_user),
        asset_service: AssetService = Depends(get_asset_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        asset = await asset_service.get(asset_id)
        member = await project_service.require_member(asset.project_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(tuple(r.value for r in allowed_roles))
        return member

    return _checker


def require_finding_view_permission() -> Callable[..., Awaitable[ProjectMember]]:
    """For `GET /findings/{finding_id}` — any project member may view."""

    async def _checker(
        finding_id: UUID,
        current_user: User = Depends(get_current_user),
        finding_service: FindingService = Depends(get_finding_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        finding = await finding_service.get(finding_id)
        return await project_service.require_member(finding.project_id, current_user.id)

    return _checker


def require_finding_edit_permission() -> (
    Callable[..., Awaitable[ProjectMember | OrganizationMember]]
):
    """For `PATCH /findings/{finding_id}/status` — scan-capable roles or org admin."""

    async def _checker(
        finding_id: UUID,
        current_user: User = Depends(get_current_user),
        finding_service: FindingService = Depends(get_finding_service),
        project_service: ProjectService = Depends(get_project_service),
        org_service: OrganizationService = Depends(get_organization_service),
    ) -> ProjectMember | OrganizationMember:
        finding = await finding_service.get(finding_id)
        return await _check_scan_launch_permission(
            finding.project_id, current_user, project_service, org_service
        )

    return _checker


# --- H1: resource-first authorization for workflow / evidence resources ------
#
# `require_project_role` binds `project_id` from the route PATH. Routes keyed
# by a workflow/step/execution/evidence id have no such path segment, so
# FastAPI resolves `project_id` as a *query* parameter there — meaning the
# caller, not the resource, decides which project the membership check runs
# against. That is a cross-project IDOR: a member of any project can read,
# mutate or delete another project's workflow by passing `?project_id=<their
# own project>`.
#
# The dependencies below are resource-first: load the addressed resource,
# derive its owning project from the resource itself, and only then check
# membership. A caller-supplied `project_id` is never consulted.


def require_project_role_for_workflow(
    *allowed_roles: ProjectRole,
) -> Callable[..., Awaitable[ProjectMember]]:
    """For routes keyed by `{workflow_id}` alone (get/update/delete/activate/
    archive/steps/executions). Derives the owning project from the workflow."""

    async def _checker(
        workflow_id: UUID,
        current_user: User = Depends(get_current_user),
        workflow_service: WorkflowService = Depends(get_workflow_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        workflow = await workflow_service.get(workflow_id)
        member = await project_service.require_member(workflow.project_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(tuple(r.value for r in allowed_roles))
        return member

    return _checker


def require_project_role_for_workflow_step(
    *allowed_roles: ProjectRole,
) -> Callable[..., Awaitable[ProjectMember]]:
    """For routes keyed by `{step_id}` alone.

    A step is authorized through its PARENT workflow (never independently):
    step -> workflow -> project. This mirrors `require_project_role_for_action`
    for autonomous actions.
    """

    async def _checker(
        step_id: UUID,
        current_user: User = Depends(get_current_user),
        step_repo: SqlAlchemyWorkflowStepRepository = Depends(get_workflow_step_repository),
        workflow_service: WorkflowService = Depends(get_workflow_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        step = await step_repo.get(step_id)
        if step is None:
            raise WorkflowStepNotFoundError(step_id)
        workflow = await workflow_service.get(step.workflow_id)
        member = await project_service.require_member(workflow.project_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(tuple(r.value for r in allowed_roles))
        return member

    return _checker


def require_project_role_for_workflow_execution(
    *allowed_roles: ProjectRole,
) -> Callable[..., Awaitable[ProjectMember]]:
    """For routes keyed by `{execution_id}` alone (view/cancel an execution).

    The execution carries a denormalized `project_id`; the parent workflow is
    authoritative, so verify the two agree (defense in depth) before
    authorizing against the workflow's project.
    """

    async def _checker(
        execution_id: UUID,
        current_user: User = Depends(get_current_user),
        workflow_service: WorkflowService = Depends(get_workflow_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        execution = await workflow_service.get_execution(execution_id)
        workflow = await workflow_service.get(execution.workflow_id)
        if execution.project_id != workflow.project_id:
            raise WorkflowExecutionNotFoundError(execution_id)
        member = await project_service.require_member(workflow.project_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(tuple(r.value for r in allowed_roles))
        return member

    return _checker


def require_evidence_view_permission() -> Callable[..., Awaitable[ProjectMember]]:
    """For routes keyed by `{evidence_id}` alone (metadata + content download).

    H1 — previously these routes used `require_finding_view_permission()`,
    which binds `finding_id` as a *query* parameter. The caller therefore
    chose which finding's project gated access to an evidence record they
    could otherwise name directly, leaking another project's evidence
    content and metadata.

    Evidence is authorized through its authoritative chain instead:
    evidence -> finding -> project.
    """

    async def _checker(
        evidence_id: UUID,
        current_user: User = Depends(get_current_user),
        evidence_service: EvidenceService = Depends(get_evidence_service),
        finding_service: FindingService = Depends(get_finding_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        evidence = await evidence_service.get(evidence_id)
        finding = await finding_service.get(evidence.finding_id)
        return await project_service.require_member(finding.project_id, current_user.id)

    return _checker


def require_risk_score_view_permission() -> Callable[..., Awaitable[ProjectMember]]:
    """H3 — for `GET /ai/risk-scores/{score_id}`.

    That route previously declared only `get_current_user`, so ANY
    authenticated user could read ANY project's risk score from its UUID
    alone — disclosing `base_score`, `effective_score` and `ai_rationale`
    (verified live in the H2 investigation).

    It is keyed by `{score_id}`, which carries no project segment, so
    `require_project_role` cannot apply and a caller-supplied project must
    never be trusted. The chain is resolved from stored rows instead:

        score_id -> RiskScore -> score.finding_id -> Finding -> finding.project_id

    `risk_scores.finding_id` is a NOT NULL FK to `findings.id`
    (`ondelete="CASCADE"`), so the finding is the score's authoritative
    owner and its `project_id` is the project the caller must belong to.

    The score is loaded through `RiskEngineService.get_risk_score`, which is
    the same call the handler makes, so a missing score keeps its existing
    `RiskScoreNotFoundError` -> 404 behaviour rather than introducing a
    parallel not-found path. Three queries, each necessary: score, finding,
    membership. `get_finding_repository` is used rather than
    `get_finding_service` because the latter builds an `AssetRepository` and
    a `GraphService` that this check never touches.
    """

    async def _checker(
        score_id: UUID,
        current_user: User = Depends(get_current_user),
        risk_engine: RiskEngineService = Depends(get_risk_engine_service),
        finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        score = await risk_engine.get_risk_score(score_id)
        finding = await finding_repo.get(score.finding_id)
        if finding is None:
            # Defence in depth: the FK is CASCADE, so this should be
            # unreachable. Reported as not-found rather than falling through
            # to a membership check against an unknown project.
            raise FindingNotFoundError(score.finding_id)
        return await project_service.require_member(finding.project_id, current_user.id)

    return _checker


def get_client_ip(request: Request) -> str | None:
    """Best-effort client IP extraction for audit logging (SRS §16.5)."""
    if request.client is None:
        return None
    return request.client.host


def require_report_view_permission() -> Callable[..., Awaitable[ProjectMember]]:
    """Permission dependency for report routes keyed by `{report_id}`."""

    async def _checker(
        report_id: UUID,
        current_user: User = Depends(get_current_user),
        report_service: ReportService = Depends(get_report_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        report = await report_service.get(report_id)
        return await project_service.require_member(report.project_id, current_user.id)

    return _checker


def require_report_edit_permission() -> (
    Callable[..., Awaitable[ProjectMember | OrganizationMember]]
):
    """
    Permission dependency for report routes keyed by `{report_id}` alone
    (generate version, finalize, export PDF). Resolves the report's owning
    project first, then applies the exact same rule as launching a scan
    (scan-capable project roles or organization admin).
    """

    async def _checker(
        report_id: UUID,
        current_user: User = Depends(get_current_user),
        report_service: ReportService = Depends(get_report_service),
        project_service: ProjectService = Depends(get_project_service),
        org_service: OrganizationService = Depends(get_organization_service),
    ) -> ProjectMember | OrganizationMember:
        report = await report_service.get(report_id)
        return await _check_scan_launch_permission(
            report.project_id, current_user, project_service, org_service
        )

    return _checker


def require_report_version_view_permission() -> Callable[..., Awaitable[ProjectMember]]:
    """
    Permission dependency for report-version routes keyed by `{version_id}`
    alone (get metadata, download). Resolves the version's owning report
    and project first, then requires project membership — a report version's
    permissions are always its project's permissions.
    """

    async def _checker(
        version_id: UUID,
        current_user: User = Depends(get_current_user),
        report_version_repo: SqlAlchemyReportVersionRepository = Depends(
            get_report_version_repository
        ),
        report_service: ReportService = Depends(get_report_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        version = await report_version_repo.get(version_id)
        if version is None:
            raise HTTPException(status_code=404, detail="Report version not found.")
        report = await report_service.get(version.report_id)
        return await project_service.require_member(report.project_id, current_user.id)

    return _checker


def require_report_version_diff_permission() -> Callable[..., Awaitable[ProjectMember]]:
    """
    Permission dependency for the diff route keyed by `{version_id_a}` and
    `{version_id_b}` — resolves the first version's owning project and
    requires project membership (same rule as any report-version view).
    """

    async def _checker(
        version_id_a: UUID,
        current_user: User = Depends(get_current_user),
        report_version_repo: SqlAlchemyReportVersionRepository = Depends(
            get_report_version_repository
        ),
        report_service: ReportService = Depends(get_report_service),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        version = await report_version_repo.get(version_id_a)
        if version is None:
            raise HTTPException(status_code=404, detail="Report version not found.")
        report = await report_service.get(version.report_id)
        return await project_service.require_member(report.project_id, current_user.id)

    return _checker


# --- Autonomous Orchestration (M7.4) ----------------------------------------


def get_autonomous_run_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyAutonomousRunRepository:
    return SqlAlchemyAutonomousRunRepository(session)


def get_autonomous_action_repository(
    session: AsyncSession = Depends(get_db_session),
) -> SqlAlchemyAutonomousRunActionRepository:
    return SqlAlchemyAutonomousRunActionRepository(session)


def get_autonomous_service(
    run_repo: SqlAlchemyAutonomousRunRepository = Depends(get_autonomous_run_repository),
    action_repo: SqlAlchemyAutonomousRunActionRepository = Depends(
        get_autonomous_action_repository
    ),
    scan_service: ScanService = Depends(get_scan_service),
) -> AutonomousService:
    return AutonomousService(
        run_repo=run_repo,
        action_repo=action_repo,
        # M7.4 Phase 4: cancelling a run soft-cancels the scans its executed
        # actions dispatched (never kills subprocesses / bypasses the executor).
        scan_canceller=scan_service.cancel,
    )


def get_action_classification_policy() -> ActionClassificationPolicy:
    return ActionClassificationPolicy()


def get_autonomous_recovery_service(
    autonomous_service: AutonomousService = Depends(get_autonomous_service),
    planner: PlannerService = Depends(get_planner_service),
    scan_service: ScanService = Depends(get_scan_service),
    scan_repo: SqlAlchemyScanRepository = Depends(get_scan_repository),
    audit_repo: SqlAlchemyAuditLogRepository = Depends(get_audit_log_repository),
    settings: Settings = Depends(get_settings),
) -> AutonomousRecoveryService:
    return AutonomousRecoveryService(
        autonomous_service=autonomous_service,
        planner=planner,
        launcher=scan_service.create,
        scan_repository=scan_repo,
        audit_repository=audit_repo,
        max_retries_per_action=settings.AUTONOMOUS_MAX_RETRIES_PER_ACTION,
    )


def get_autonomous_orchestrator(
    autonomous_service: AutonomousService = Depends(get_autonomous_service),
    planner: PlannerService = Depends(get_planner_service),
    scan_service: ScanService = Depends(get_scan_service),
    run_repo: SqlAlchemyAutonomousRunRepository = Depends(get_autonomous_run_repository),
    audit_repo: SqlAlchemyAuditLogRepository = Depends(get_audit_log_repository),
    classification: ActionClassificationPolicy = Depends(get_action_classification_policy),
    action_repo: SqlAlchemyAutonomousRunActionRepository = Depends(
        get_autonomous_action_repository
    ),
    scan_repo: SqlAlchemyScanRepository = Depends(get_scan_repository),
    tool_result_repo: SqlAlchemyToolResultRepository = Depends(get_tool_result_repository),
    asset_repo: SqlAlchemyAssetRepository = Depends(get_asset_repository),
    finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
    target_repo: SqlAlchemyTargetRepository = Depends(get_target_repository),
    recovery: AutonomousRecoveryService = Depends(get_autonomous_recovery_service),
) -> AutonomousOrchestrator:
    observation = ObservationIngestService(
        action_repository=action_repo,
        scan_repository=scan_repo,
        tool_result_repository=tool_result_repo,
        asset_repository=asset_repo,
        finding_repository=finding_repo,
        target_repository=target_repo,
    )
    return AutonomousOrchestrator(
        autonomous_service=autonomous_service,
        planner=planner,
        launcher=scan_service.create,
        run_repository=run_repo,
        classification=classification,
        audit_repository=audit_repo,
        observation=observation,
        recovery=recovery,
    )
