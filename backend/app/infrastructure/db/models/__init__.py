"""
ORM model registry.

Importing this module has the side effect of registering every model
class on `Base.metadata` (SQLAlchemy's declarative registration). This
is what `alembic/env.py` needs imported before `--autogenerate` can see
the full schema — without it, `target_metadata` would be empty and
every migration would generate a "drop everything" diff.
"""

from __future__ import annotations

from app.infrastructure.db.models.ai_engine import (
    AIContextMemoryModel,
    PlannedActionModel,
    PromptTemplateModel,
    RiskScoreModel,
)
from app.infrastructure.db.models.asset import AssetModel
from app.infrastructure.db.models.asset_observation import AssetObservationModel
from app.infrastructure.db.models.audit_log import AuditLogModel
from app.infrastructure.db.models.authorization import AuthorizationRecordModel
from app.infrastructure.db.models.autonomous import AutonomousRunActionModel, AutonomousRunModel
from app.infrastructure.db.models.event_outbox import EventOutboxModel
from app.infrastructure.db.models.evidence import EvidenceModel
from app.infrastructure.db.models.finding import FindingModel, finding_tool_results
from app.infrastructure.db.models.graph import GraphEdgeModel, GraphNodeModel
from app.infrastructure.db.models.identity import SessionModel, UserModel
from app.infrastructure.db.models.notification import NotificationModel
from app.infrastructure.db.models.organization import (
    OrganizationInvitationModel,
    OrganizationMemberModel,
    OrganizationModel,
)
from app.infrastructure.db.models.project import ProjectMemberModel, ProjectModel
from app.infrastructure.db.models.report import ReportModel, ReportVersionModel
from app.infrastructure.db.models.scan import ScanModel
from app.infrastructure.db.models.target import TargetModel
from app.infrastructure.db.models.tool_result import ToolResultModel
from app.infrastructure.db.models.workflow import (
    ScheduleModel,
    WorkflowExecutionModel,
    WorkflowModel,
    WorkflowStepModel,
)

__all__ = [
    "AIContextMemoryModel",
    "AssetModel",
    "AssetObservationModel",
    "AutonomousRunActionModel",
    "AutonomousRunModel",
    "AuditLogModel",
    "AuthorizationRecordModel",
    "EvidenceModel",
    "EventOutboxModel",
    "PlannedActionModel",
    "PromptTemplateModel",
    "RiskScoreModel",
    "SessionModel",
    "UserModel",
    "OrganizationInvitationModel",
    "OrganizationMemberModel",
    "OrganizationModel",
    "NotificationModel",
    "ProjectMemberModel",
    "ProjectModel",
    "ReportModel",
    "ReportVersionModel",
    "ScanModel",
    "ScheduleModel",
    "TargetModel",
    "ToolResultModel",
    "FindingModel",
    "finding_tool_results",
    "GraphNodeModel",
    "GraphEdgeModel",
    "WorkflowModel",
    "WorkflowStepModel",
    "WorkflowExecutionModel",
]
