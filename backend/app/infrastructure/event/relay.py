"""Outbox relay (M7.5 Phase 4-B2 / 4-B3).

Runs the §13 claim loop for the durable event outbox: requeue stale
leases, claim the next due batch and COMMIT the claim, deliver each
event OUTSIDE any transaction (dry-run by default), then settle every
event — ``mark_delivered`` on success, ``mark_failed`` with a
deterministic retry/backoff ``retry_at`` on a retryable delivery error,
or ``retry_at=None`` (the terminal dead-letter) on a
`TerminalDeliveryError` / exhausted attempt budget (Phase 4-B3) —
inside ONE final transaction. Every pass also republishes the
observational outbox gauges and run metrics (Phase 4-B3); a gauging
failure never fails the pass.

Deliberately free of any framework dependency: Celery Beat calls
``run_outbox_relay`` (via the gated ``specter.outbox_relay`` task,
§13-e) and injects the session factory, so the loop stays unit-testable
and reusable by a non-Celery supervisor.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import metrics
from app.domain.entities import OutboxEvent
from app.domain.exceptions import OutboxTransitionError, TerminalDeliveryError
from app.infrastructure.db.repositories.event_outbox_repository import (
    SqlAlchemyOutboxEventRepository,
    count_delivering_events,
    count_pending_events,
    oldest_pending_age_seconds,
)
from app.infrastructure.event.delivery import (
    DeliveryAdapter,
    to_event_envelope,
)

logger = structlog.get_logger(__name__)

DEFAULT_LEASE = timedelta(minutes=5)

# Floor of the exponential-backoff exponent: caps ``base * 2**exponent``
# well below the point at which a 64-bit float overflows to infinity even
# with a misconfigured ``max_delay_seconds`` base.
_MAX_BACKOFF_EXPONENT = 30


@dataclass(frozen=True)
class RetryPolicy:
    """Deterministic retry/backoff policy for failed outbox deliveries (4-B3).

    ``base_delay_seconds`` is the delay of the first retry; the delay
    then doubles per attempt up to ``max_delay_seconds``. ``jitter_seconds``
    is the one-sided half-range of the deterministic jitter added to every
    delay: the jitter is derived from the event id via SHA-256, so a given
    event gets the same delay on every re-run (test-reproducible, no RNG),
    but distinct events spread apart under a busy queue to avoid
    thundering-herd re-claims.
    """

    base_delay_seconds: float = 5.0
    max_delay_seconds: float = 300.0
    jitter_seconds: float = 5.0


# Backwards-compatible callback seam for existing relay integrations.
# Phase 4-B4 adds the explicit `DeliveryAdapter` contract below.
DeliveryFn = Callable[[OutboxEvent], Awaitable[None]]

# How the relay opens the short-lived transactions of the §13 loop.
SessionFactory = Callable[[], AsyncSession]


@dataclass
class OutboxRelayResult:
    """Summary of one relay pass (Phase 4-B2 / 4-B3).

    ``claimed`` is the batch size from `claim_next_batch`;
    ``delivered``/``dead_lettered``/``retryable_failures`` are the settled
    outcomes of that claimed batch (4-B3: a retryable delivery error is
    re-queued with a backoff ``retry_at`` instead of being dead-lettered
    immediately); ``lost_race`` counts claimed rows that were settled by
    someone else first (a requeue + re-claim elsewhere) and are therefore
    left untouched. The requeue count is surfaced via structured logs,
    not this struct, so the result stays the worker-visible outcome.
    """

    claimed: int = 0
    delivered: int = 0
    dead_lettered: int = 0
    lost_race: int = 0
    retryable_failures: int = 0


def _retry_delay_seconds(
    attempts: int,
    event_id: UUID,
    policy: RetryPolicy,
) -> float:
    """Phase 4-B3: deterministic, jittered exponential-backoff delay.

    ``attempts`` is the post-claim attempt count (already incremented by
    `claim_next_batch`), so the first failure of a fresh event yields the
    base delay. The exponent is clamped to `_MAX_BACKOFF_EXPONENT` and the
    resulting delay to ``policy.max_delay_seconds``. The jitter is a signed
    offset in ``[-jitter_seconds, +jitter_seconds]`` derived from the event
    id, so it is stable across restarts and workers. The delay is never
    negative.
    """
    exponent = min(max(attempts - 1, 0), _MAX_BACKOFF_EXPONENT)
    cap = min(policy.base_delay_seconds * (2.0**exponent), policy.max_delay_seconds)

    digest = hashlib.sha256(str(event_id).encode()).digest()[:4]
    signed = int.from_bytes(digest, "big")
    half = int(policy.jitter_seconds)
    jitter = signed % (2 * half + 1) - half

    return max(cap + jitter, 0.0)


async def _dry_run_deliver(event: OutboxEvent) -> None:
    """Phase 4-B2 placeholder delivery: log a structured trace, persist nothing.

    Deliberately never raises, so every claimed event reaches a terminal
    settlement in this phase.
    """
    logger.info(
        "outbox_relay_dry_run_delivered",
        event_id=str(event.id),
        event_type=event.event_type,
        schema_version=event.schema_version,
        occurred_at=event.occurred_at.isoformat(),
    )


async def _publish_outbox_gauges(
    session_factory: SessionFactory,
    now: datetime,
) -> None:
    """Phase 4-B3: refresh the observational outbox gauges from the DB.

    Runs in its own short session so a slow snapshot never extends the
    claim or settlement transactions. Overwrites whatever the pass set
    directly with the authoritative counts at this instant.
    """
    async with session_factory() as session:
        metrics.set_gauge(
            "outbox_relay_in_flight",
            await count_delivering_events(session),
        )
        metrics.set_gauge(
            "outbox_relay_pending",
            await count_pending_events(session),
        )
        metrics.set_gauge(
            "outbox_relay_oldest_pending_age_seconds",
            await oldest_pending_age_seconds(session, now),
        )


async def run_outbox_relay(
    *,
    session_factory: SessionFactory,
    now: datetime | None = None,
    limit: int = 50,
    lease: timedelta = DEFAULT_LEASE,
    deliver: DeliveryFn = _dry_run_deliver,
    adapter: DeliveryAdapter | None = None,
    retry_policy: RetryPolicy = RetryPolicy(),
) -> OutboxRelayResult:
    """Run one pass of the §13 relay loop.

    Transaction flow (three transactions, per §13 / §20 — an external
    delivery is never performed while holding a row lock):

      1. Require expired leases back to ``pending``, then claim the next
         due batch (``FOR UPDATE SKIP LOCKED``) and COMMIT. A crash here
         still leaves the batch claimed only until its lease expires, and
         anything before the claim commit simply stays ``pending``.
      2. Deliver every claimed event OUTSIDE any transaction, so a slow
         or hanging transport never blocks the claim commit (or another
         worker's ``requeue_expired``). A raising delivery is classified
         (4-B3): `TerminalDeliveryError` dead-letters that single event,
         any other exception is retried on a backoff schedule — a single
         bad event never aborts the pass.
      3. Settle every event in ONE final transaction: ``mark_delivered``
         on success; ``mark_failed(retry_at=None)`` on a terminal
         delivery error or when the attempt budget is exhausted;
         ``mark_failed(retry_at=now + delay)`` on a retryable delivery
         error. A lost claim race raises `OutboxTransitionError` for that
         row (requeued and re-claimed elsewhere) — it is skipped and the
         other worker owns it.

    Every pass — empty batch or not — also increments the run counter,
    republishes the outbox gauges (best-effort: a gauging failure is
    logged and ignored) and records the run-duration histogram. The pass
    never schedules sleeps itself; ``next_retry_at`` is the backoff gate.
    """
    resolved_now = now or datetime.now(UTC)
    run_started = time.monotonic()
    metrics.inc_counter("outbox_relay_runs_total")

    # --- Transaction 1: requeue + claim (fires the lease). ---
    async with session_factory() as session:
        repository = SqlAlchemyOutboxEventRepository(session)
        requeued = await repository.requeue_expired(resolved_now)
        if requeued:
            logger.info(
                "outbox_relay_requeued",
                count=len(requeued),
                lease_seconds=lease.total_seconds(),
            )
        events = await repository.claim_next_batch(
            resolved_now,
            limit=limit,
            lease=lease,
        )
        await session.commit()

    result = OutboxRelayResult(claimed=len(events))
    metrics.set_gauge("outbox_relay_in_flight", len(events))

    if events:
        # --- Transaction-free delivery pass. ---
        delivery_errors: dict[UUID, str] = {}
        terminal_ids: set[UUID] = set()
        for event in events:
            try:
                if adapter is None:
                    await deliver(event)
                else:
                    delivery_result = await adapter.deliver(to_event_envelope(event))
                    if not delivery_result.success:
                        raise RuntimeError(delivery_result.error or "adapter rejected event")
            except Exception as exc:  # noqa: BLE001 - one bad event never blocks the pass
                message = f"{type(exc).__name__}: {exc}"
                delivery_errors[event.id] = message
                if isinstance(exc, TerminalDeliveryError):
                    terminal_ids.add(event.id)
                logger.warning(
                    "outbox_relay_delivery_failed",
                    event_id=str(event.id),
                    event_type=event.event_type,
                    error=message,
                    terminal=event.id in terminal_ids,
                )

        # --- Transaction 2: settle the whole claimed batch at once. ---
        async with session_factory() as session:
            repository = SqlAlchemyOutboxEventRepository(session)
            for event in events:
                metrics.inc_counter(
                    "outbox_relay_events_processed_total",
                    tags={"event_type": event.event_type},
                )
                try:
                    error = delivery_errors.get(event.id)
                    if error is None:
                        await repository.mark_delivered(event.id)
                        result.delivered += 1
                        metrics.inc_counter(
                            "outbox_relay_events_delivered_total",
                            tags={"event_type": event.event_type},
                        )
                    else:
                        exhausted = (
                            event.max_attempts is not None and event.attempts >= event.max_attempts
                        )
                        if event.id in terminal_ids or exhausted:
                            await repository.mark_failed(event.id, error=error, retry_at=None)
                            result.dead_lettered += 1
                            metrics.inc_counter(
                                "outbox_relay_events_dead_lettered_total",
                                tags={"event_type": event.event_type},
                            )
                        else:
                            retry_at = resolved_now + timedelta(
                                seconds=_retry_delay_seconds(event.attempts, event.id, retry_policy)
                            )
                            await repository.mark_failed(event.id, error=error, retry_at=retry_at)
                            result.retryable_failures += 1
                            metrics.inc_counter(
                                "outbox_relay_events_retryable_failed_total",
                                tags={"event_type": event.event_type},
                            )
                except OutboxTransitionError:
                    # Requeued and re-claimed elsewhere while we were delivering;
                    # that worker owns it now. Leave the row untouched.
                    result.lost_race += 1
                    metrics.inc_counter(
                        "outbox_relay_events_lost_race_total",
                        tags={"event_type": event.event_type},
                    )
            await session.commit()

    try:
        await _publish_outbox_gauges(session_factory, resolved_now)
    except Exception:  # noqa: BLE001 - a metrics snapshot never fails the pass
        logger.warning("outbox_relay_gauge_publish_failed")

    metrics.observe_histogram(
        "outbox_relay_run_duration_seconds",
        time.monotonic() - run_started,
    )

    logger.info(
        "outbox_relay_completed",
        claimed=result.claimed,
        delivered=result.delivered,
        dead_lettered=result.dead_lettered,
        lost_race=result.lost_race,
        retryable_failures=result.retryable_failures,
    )
    return result
