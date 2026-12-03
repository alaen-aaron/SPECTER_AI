"""Project-scoped in-app notification endpoints (SRS FR-12.2)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.v1.deps import get_current_user, get_notification_service, require_project_role
from app.api.v1.schemas.notifications import NotificationListResponse, NotificationResponse
from app.application.notification_service import NotificationService
from app.domain.entities import ProjectMember, User

router = APIRouter(tags=["notifications"])


@router.get(
    "/projects/{project_id}/notifications",
    response_model=NotificationListResponse,
    summary="List notifications for the authenticated project member",
)
async def list_notifications(
    project_id: UUID,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    unread_only: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    _member: ProjectMember = Depends(require_project_role()),
    service: NotificationService = Depends(get_notification_service),
) -> NotificationListResponse:
    rows = await service.list_for_user_project(
        project_id,
        current_user.id,
        limit=limit + 1,
        offset=offset,
        unread_only=unread_only,
    )
    has_more = len(rows) > limit
    items = rows[:limit]
    return NotificationListResponse(
        items=items,
        limit=limit,
        offset=offset,
        next_offset=offset + limit if has_more else None,
    )


@router.post(
    "/projects/{project_id}/notifications/{notification_id}/read",
    response_model=NotificationResponse,
    summary="Mark one of the current member's project notifications as read",
)
async def mark_notification_read(
    project_id: UUID,
    notification_id: UUID,
    current_user: User = Depends(get_current_user),
    _member: ProjectMember = Depends(require_project_role()),
    service: NotificationService = Depends(get_notification_service),
) -> NotificationResponse:
    row = await service.mark_read(notification_id, project_id, current_user.id)
    return NotificationResponse.model_validate(row)
