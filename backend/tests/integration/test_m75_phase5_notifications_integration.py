"""Postgres integration tests for idempotent campaign notification delivery."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.domain.value_objects import OrganizationRole, ProjectRole, ProjectState
from app.infrastructure.db.models.identity import UserModel
from app.infrastructure.db.models.notification import NotificationModel
from app.infrastructure.db.models.organization import (
    OrganizationMemberModel,
    OrganizationModel,
)
from app.infrastructure.db.models.project import ProjectMemberModel, ProjectModel
from app.infrastructure.db.repositories.notification_repository import (
    SqlAlchemyNotificationRepository,
)
from app.infrastructure.event.delivery import EventEnvelope
from app.infrastructure.event.notification_adapter import InAppNotificationDeliveryAdapter
from tests.integration.conftest import requires_postgres

pytestmark = requires_postgres


@pytest.mark.asyncio
async def test_campaign_delivery_is_project_scoped_per_user_and_idempotent() -> None:
    engine = create_async_engine(str(get_settings().DATABASE_URL))
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    org_id, project_id = uuid4(), uuid4()
    owner_id, tester_id, outsider_id = uuid4(), uuid4(), uuid4()
    event_id, run_id = uuid4(), uuid4()
    now = datetime.now(UTC)

    try:
        async with session_factory() as session:
            session.add(OrganizationModel(id=org_id, name=f"notifications-{org_id}"))
            for user_id, suffix in (
                (owner_id, "owner"),
                (tester_id, "tester"),
                (outsider_id, "outsider"),
            ):
                session.add(
                    UserModel(
                        id=user_id,
                        email=f"{suffix}-{user_id}@example.test",
                        password_hash="unused",
                        full_name=suffix,
                        is_active=True,
                    )
                )
            session.add(
                ProjectModel(
                    id=project_id,
                    organization_id=org_id,
                    name="notification test project",
                    description=None,
                    state=ProjectState.ACTIVE.value,
                    tags=[],
                    client_metadata={},
                )
            )
            session.add_all(
                [
                    OrganizationMemberModel(
                        organization_id=org_id,
                        user_id=owner_id,
                        role=OrganizationRole.OWNER.value,
                    ),
                    ProjectMemberModel(
                        project_id=project_id,
                        user_id=owner_id,
                        role=ProjectRole.OWNER.value,
                    ),
                    ProjectMemberModel(
                        project_id=project_id,
                        user_id=tester_id,
                        role=ProjectRole.TESTER.value,
                    ),
                ]
            )
            await session.commit()

        adapter = InAppNotificationDeliveryAdapter(session_factory)
        envelope = EventEnvelope(
            specversion="1.0",
            id=str(event_id),
            type="campaign.run.completed",
            source="specter-ai",
            time=now,
            data={"run_id": str(run_id), "error_message": "must not be exposed"},
            subject=str(project_id),
        )
        assert (await adapter.deliver(envelope)).success
        assert (await adapter.deliver(envelope)).success

        async with session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(NotificationModel)
                        .where(NotificationModel.event_id == event_id)
                        .order_by(NotificationModel.user_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(rows) == 2
            assert {row.user_id for row in rows} == {owner_id, tester_id}
            assert {row.resource_id for row in rows} == {run_id}
            assert all(row.title == "Autonomous campaign completed" for row in rows)
            assert all("must not be exposed" not in row.message for row in rows)

            repository = SqlAlchemyNotificationRepository(session)
            unread = await repository.list_for_user_project(
                project_id,
                owner_id,
                limit=10,
                offset=0,
                unread_only=True,
            )
            assert len(unread) == 1
            marked = await repository.mark_read(
                unread[0].id,
                project_id,
                owner_id,
                datetime.now(UTC),
            )
            assert marked is not None and marked.read_at is not None
            await session.commit()

            unread_after = await repository.list_for_user_project(
                project_id,
                owner_id,
                limit=10,
                offset=0,
                unread_only=True,
            )
            assert unread_after == []

    finally:
        async with session_factory() as session:
            await session.execute(
                delete(NotificationModel).where(NotificationModel.project_id == project_id)
            )
            await session.execute(delete(ProjectModel).where(ProjectModel.id == project_id))
            await session.execute(delete(OrganizationModel).where(OrganizationModel.id == org_id))
            await session.execute(
                delete(UserModel).where(UserModel.id.in_([owner_id, tester_id, outsider_id]))
            )
            await session.commit()
        await engine.dispose()
