"""Authorization and recipient-isolation tests for in-app notifications."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.v1.deps import (
    get_current_user,
    get_notification_service,
    get_organization_service,
    get_project_service,
)
from app.application.notification_service import NotificationService
from app.application.organization_service import OrganizationService
from app.application.project_service import ProjectService
from app.domain.entities import Notification, User
from app.domain.value_objects import ProjectRole
from app.main import create_app
from tests.fakes import (
    FakeAuthorizationRecordRepository,
    FakeOrganizationRepository,
    FakeProjectRepository,
)


class _MemoryNotificationRepository:
    def __init__(self) -> None:
        self.rows: list[Notification] = []

    async def list_project_member_ids(self, project_id: UUID) -> list[UUID]:
        return []

    async def add_many(self, notifications: list[Notification]) -> None:
        self.rows.extend(notifications)

    async def list_for_user_project(
        self,
        project_id: UUID,
        user_id: UUID,
        limit: int,
        offset: int,
        unread_only: bool,
    ) -> list[Notification]:
        rows = [
            row
            for row in self.rows
            if row.project_id == project_id
            and row.user_id == user_id
            and (not unread_only or row.read_at is None)
        ]
        return rows[offset : offset + limit]

    async def mark_read(
        self,
        notification_id: UUID,
        project_id: UUID,
        user_id: UUID,
        read_at: datetime,
    ) -> Notification | None:
        for row in self.rows:
            if (
                row.id == notification_id
                and row.project_id == project_id
                and row.user_id == user_id
            ):
                if row.read_at is None:
                    row.read_at = read_at
                return row
        return None


def _user(email: str, full_name: str) -> User:
    return User(
        id=uuid4(),
        email=email,
        password_hash="unused",
        full_name=full_name,
        is_active=True,
        created_at=datetime.now(UTC),
    )


@pytest_asyncio.fixture
async def setup():
    app = create_app()
    organization_service = OrganizationService(FakeOrganizationRepository())
    project_repo = FakeProjectRepository()
    project_service = ProjectService(project_repo, FakeAuthorizationRecordRepository())

    owner = _user("notifications-owner@example.com", "Owner")
    member_without_notice = _user("notifications-member@example.com", "Member")
    outsider = _user("notifications-outsider@example.com", "Outsider")
    organization = await organization_service.create("Notifications Org", owner.id)
    project = await project_service.create(
        organization_id=organization.id,
        name="Notifications Project",
        description=None,
        tags=None,
        client_metadata=None,
        owner_user_id=owner.id,
    )
    await project_service.add_member(project.id, member_without_notice.id, ProjectRole.TESTER)

    notification_repo = _MemoryNotificationRepository()
    notification = Notification(
        id=uuid4(),
        project_id=project.id,
        user_id=owner.id,
        event_id=uuid4(),
        event_type="campaign.run.completed",
        title="Autonomous campaign completed",
        message="Review its run summary.",
        resource_type="autonomous_run",
        resource_id=uuid4(),
        created_at=datetime.now(UTC),
    )
    await notification_repo.add_many([notification])

    app.dependency_overrides[get_project_service] = lambda: project_service
    app.dependency_overrides[get_organization_service] = lambda: organization_service
    app.dependency_overrides[get_notification_service] = lambda: NotificationService(
        notification_repo
    )
    return {
        "app": app,
        "owner": owner,
        "member": member_without_notice,
        "outsider": outsider,
        "project": project,
        "notification": notification,
        "repo": notification_repo,
    }


def _client_as(app, user: User) -> AsyncClient:
    app.dependency_overrides[get_current_user] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


@pytest.mark.asyncio
async def test_project_member_lists_only_their_notifications(setup):
    async with _client_as(setup["app"], setup["owner"]) as client:
        response = await client.get(f"/api/v1/projects/{setup['project'].id}/notifications")

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == str(setup["notification"].id)
    assert body["next_offset"] is None


@pytest.mark.asyncio
async def test_project_member_cannot_read_another_members_notifications(setup):
    async with _client_as(setup["app"], setup["member"]) as client:
        response = await client.get(f"/api/v1/projects/{setup['project'].id}/notifications")

    assert response.status_code == 200, response.text
    assert response.json()["items"] == []


@pytest.mark.asyncio
async def test_non_member_cannot_list_project_notifications(setup):
    async with _client_as(setup["app"], setup["outsider"]) as client:
        response = await client.get(f"/api/v1/projects/{setup['project'].id}/notifications")

    assert response.status_code == 403, response.text


@pytest.mark.asyncio
async def test_member_can_mark_own_notification_read(setup):
    async with _client_as(setup["app"], setup["owner"]) as client:
        response = await client.post(
            f"/api/v1/projects/{setup['project'].id}/notifications/"
            f"{setup['notification'].id}/read"
        )

    assert response.status_code == 200, response.text
    assert response.json()["read_at"] is not None


@pytest.mark.asyncio
async def test_member_cannot_mark_another_members_notification_read(setup):
    notification = setup["notification"]
    notification.user_id = setup["owner"].id
    async with _client_as(setup["app"], setup["member"]) as client:
        response = await client.post(
            f"/api/v1/projects/{setup['project'].id}/notifications/{notification.id}/read"
        )

    assert response.status_code == 404, response.text
    assert response.json()["type"].endswith("notification-not-found")
