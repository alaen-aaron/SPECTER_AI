"""Idempotent in-app notification delivery for campaign lifecycle events."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.entities import Notification
from app.domain.exceptions import TerminalDeliveryError
from app.infrastructure.db.repositories.notification_repository import (
    SqlAlchemyNotificationRepository,
)
from app.infrastructure.event.delivery import DeliveryResult, EventEnvelope

SessionFactory = Callable[[], AsyncSession]

_EVENT_COPY: dict[str, tuple[str, str]] = {
    "campaign.run.started": (
        "Autonomous campaign started",
        "A scheduled campaign has started. Review its run for progress.",
    ),
    "campaign.run.completed": (
        "Autonomous campaign completed",
        "A scheduled campaign completed. Review its run summary.",
    ),
    "campaign.run.failed": (
        "Autonomous campaign failed",
        "A scheduled campaign failed. Review its run details.",
    ),
    "campaign.run.cancelled": (
        "Autonomous campaign cancelled",
        "A scheduled campaign was cancelled.",
    ),
}


class InAppNotificationDeliveryAdapter:
    """Persist one deduplicated notification per current project member.

    Delivery owns a short transaction separate from the outbox claim. The
    unique `(event_id, user_id)` constraint makes retries safe if this write
    commits but the relay process stops before settling its outbox lease.
    """

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    async def deliver(self, envelope: EventEnvelope) -> DeliveryResult:
        copy = _EVENT_COPY.get(envelope.type)
        if copy is None:
            raise TerminalDeliveryError(f"unsupported notification event: {envelope.type}")
        if envelope.subject is None:
            raise TerminalDeliveryError("campaign notification has no project subject")

        try:
            project_id = UUID(envelope.subject)
            event_id = UUID(envelope.id)
            run_id = UUID(str(envelope.data["run_id"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise TerminalDeliveryError("campaign notification envelope is invalid") from exc

        title, message = copy
        async with self._session_factory() as session:
            repository = SqlAlchemyNotificationRepository(session)
            user_ids = await repository.list_project_member_ids(project_id)
            created_at = envelope.time or datetime.now(UTC)
            await repository.add_many(
                [
                    Notification(
                        id=uuid4(),
                        project_id=project_id,
                        user_id=user_id,
                        event_id=event_id,
                        event_type=envelope.type,
                        title=title,
                        message=message,
                        resource_type="autonomous_run",
                        resource_id=run_id,
                        created_at=created_at,
                    )
                    for user_id in user_ids
                ]
            )
            await session.commit()
        return DeliveryResult(success=True)
