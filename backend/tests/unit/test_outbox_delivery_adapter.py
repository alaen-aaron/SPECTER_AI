from datetime import UTC, datetime
from uuid import uuid4

from app.domain.entities import OutboxEvent
from app.infrastructure.event.delivery import (
    DeliveryResult,
    EventEnvelope,
    LoggingDeliveryAdapter,
    to_event_envelope,
)


def test_to_event_envelope_exposes_only_delivery_fields() -> None:
    project_id = uuid4()
    event = OutboxEvent(
        id=uuid4(),
        event_type="campaign.run.started",
        schema_version=1,
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        payload={"run_id": "run-1"},
        project_id=project_id,
        attempts=8,
        last_error="internal detail",
    )

    envelope = to_event_envelope(event)

    assert envelope == EventEnvelope(
        specversion="1.0",
        id=str(event.id),
        type="campaign.run.started",
        source="specter-ai",
        time=event.occurred_at,
        data={"run_id": "run-1"},
        subject=str(project_id),
    )
    assert not hasattr(envelope, "attempts")
    assert not hasattr(envelope, "last_error")


async def test_logging_adapter_returns_success() -> None:
    envelope = EventEnvelope(
        specversion="1.0",
        id=str(uuid4()),
        type="campaign.run.completed",
        source="specter-ai",
        time=datetime(2026, 1, 1, tzinfo=UTC),
        data={},
    )

    assert await LoggingDeliveryAdapter().deliver(envelope) == DeliveryResult(success=True)
