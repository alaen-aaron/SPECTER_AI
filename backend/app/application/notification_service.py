"""Project-scoped in-app notification use cases."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from app.domain.entities import Notification
from app.domain.exceptions import NotificationNotFoundError
from app.domain.repositories import NotificationRepository


class NotificationService:
    def __init__(self, repository: NotificationRepository) -> None:
        self._repository = repository

    async def list_for_user_project(
        self,
        project_id: UUID,
        user_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
        unread_only: bool = False,
    ) -> list[Notification]:
        return await self._repository.list_for_user_project(
            project_id,
            user_id,
            limit=limit,
            offset=offset,
            unread_only=unread_only,
        )

    async def mark_read(
        self,
        notification_id: UUID,
        project_id: UUID,
        user_id: UUID,
    ) -> Notification:
        notification = await self._repository.mark_read(
            notification_id,
            project_id,
            user_id,
            datetime.now(UTC),
        )
        if notification is None:
            raise NotificationNotFoundError(notification_id)
        return notification
