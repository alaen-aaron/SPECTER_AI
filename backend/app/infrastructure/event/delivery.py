"""Delivery adapter boundary for the durable event outbox (M7.5 Phase 4-B4).

Adapters receive a deliberately small CloudEvents-shaped envelope rather than
the persistence entity. The default logging adapter is local and side-effect
free; network transports belong to the later webhook phase.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import structlog

from app.domain.entities import OutboxEvent

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class EventEnvelope:
    """Whitelisted event fields exposed to delivery consumers."""

    specversion: str
    id: str
    type: str
    source: str
    time: datetime
    data: dict[str, object]
    subject: str | None = None


@dataclass(frozen=True)
class DeliveryResult:
    """A transport's outcome; failures are retried by the relay."""

    success: bool
    error: str | None = None


class DeliveryAdapter(Protocol):
    """Transport interface. Consumers must deduplicate on ``envelope.id``."""

    async def deliver(self, envelope: EventEnvelope) -> DeliveryResult: ...


def to_event_envelope(event: OutboxEvent) -> EventEnvelope:
    """Build the stable, minimal envelope from a persisted outbox event."""
    return EventEnvelope(
        specversion=event.specversion,
        id=str(event.id),
        type=event.event_type,
        source="specter-ai",
        time=event.occurred_at,
        data=dict(event.payload),
        subject=str(event.project_id) if event.project_id is not None else None,
    )


class LoggingDeliveryAdapter:
    """Default 4-B4 adapter: record a structured trace without external I/O."""

    async def deliver(self, envelope: EventEnvelope) -> DeliveryResult:
        logger.info(
            "outbox_event_delivery_recorded",
            event_id=envelope.id,
            event_type=envelope.type,
            source=envelope.source,
            subject=envelope.subject,
        )
        return DeliveryResult(success=True)
