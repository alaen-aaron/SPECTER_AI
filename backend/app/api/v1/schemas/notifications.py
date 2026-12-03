"""Pydantic response schemas for in-app notifications."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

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
    read_at: datetime | None


class NotificationListResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: list[NotificationResponse]
    limit: int
    offset: int
    next_offset: int | None
