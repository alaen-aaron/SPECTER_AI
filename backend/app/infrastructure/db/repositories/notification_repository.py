"""SQLAlchemy repository for in-app notifications."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession as SqlAsyncSession

from app.domain.entities import Notification
from app.infrastructure.db.models.notification import NotificationModel
from app.infrastructure.db.models.project import ProjectMemberModel


def _to_entity(row: NotificationModel) -> Notification:
    return Notification(
        id=row.id,
        project_id=row.project_id,
        user_id=row.user_id,
        event_id=row.event_id,
        event_type=row.event_type,
        title=row.title,
        message=row.message,
        resource_type=row.resource_type,
        resource_id=row.resource_id,
        created_at=row.created_at,
        read_at=row.read_at,
    )


class SqlAlchemyNotificationRepository:
    """Persists deduplicated notifications and scopes reads to recipient."""

    def __init__(self, session: SqlAsyncSession) -> None:
        self._session = session

    async def list_project_member_ids(self, project_id: UUID) -> list[UUID]:
        stmt = select(ProjectMemberModel.user_id).where(ProjectMemberModel.project_id == project_id)
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def add_many(self, notifications: list[Notification]) -> None:
        if not notifications:
            return
        rows = [
            {
                "id": notification.id,
                "project_id": notification.project_id,
                "user_id": notification.user_id,
                "event_id": notification.event_id,
                "event_type": notification.event_type,
                "title": notification.title,
                "message": notification.message,
                "resource_type": notification.resource_type,
                "resource_id": notification.resource_id,
                "created_at": notification.created_at,
                "read_at": notification.read_at,
            }
            for notification in notifications
        ]
        stmt = (
            insert(NotificationModel)
            .values(rows)
            .on_conflict_do_nothing(constraint="uq_notifications_event_user")
        )
        await self._session.execute(stmt)
        await self._session.flush()

    async def list_for_user_project(
        self,
        project_id: UUID,
        user_id: UUID,
        limit: int,
        offset: int,
        unread_only: bool,
    ) -> list[Notification]:
        stmt = select(NotificationModel).where(
            NotificationModel.project_id == project_id,
            NotificationModel.user_id == user_id,
        )
        if unread_only:
            stmt = stmt.where(NotificationModel.read_at.is_(None))
        stmt = stmt.order_by(NotificationModel.created_at.desc(), NotificationModel.id.desc())
        stmt = stmt.offset(offset).limit(limit)
        result = await self._session.execute(stmt)
        return [_to_entity(row) for row in result.scalars().all()]

    async def mark_read(
        self,
        notification_id: UUID,
        project_id: UUID,
        user_id: UUID,
        read_at: datetime,
    ) -> Notification | None:
        stmt = (
            update(NotificationModel)
            .where(
                NotificationModel.id == notification_id,
                NotificationModel.project_id == project_id,
                NotificationModel.user_id == user_id,
            )
            .values(read_at=func.coalesce(NotificationModel.read_at, read_at))
            .returning(NotificationModel)
        )
        result = await self._session.execute(stmt)
        row = result.scalar_one_or_none()
        await self._session.flush()
        return _to_entity(row) if row is not None else None
