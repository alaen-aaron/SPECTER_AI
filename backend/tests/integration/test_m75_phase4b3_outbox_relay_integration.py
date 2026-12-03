"""
M7.5 Phase 4-B3 — outbox relay retry/backoff + terminal dead-letter (real Postgres).

Verifies the Phase 4-B3 settlement classification end-to-end against the
real repository:

  * Proof A — a retryable delivery error (`RuntimeError`) re-queues that
    single event to `pending` with a deterministic backoff `next_retry_at`
    while a `TerminalDeliveryError` dead-letters its event immediately.
  * Proof B — a re-queued event is claimable again once `now` passes its
    `next_retry_at` (fresh claim bumps `attempts` again).
  * Proof C — the attempt budget (`max_attempts`) is enforced: exhaustion
    dead-letters on the very first failure (`max_attempts=1`) and on the
    final retry (`max_attempts=2`, two passes).
  * Proof D — existing `dead_letter` rows are never re-claimed.
  * Proof E — two concurrent relay workers (two session factories) race
    one batch with exactly one claim winner.
  * Proof F — the retry schedule is durable across an engine/process
    restart (fresh engine reads the same `next_retry_at` and completes
    the retry).

The delay itself is deterministic and derived from the event id (SHA-256),
so Proof A asserts the exact expected `next_retry_at` against the shared
formula without any sleeps, and Proof B/C/F advance `now` past
`next_retry_at` instead of waiting.

Skipped automatically when DATABASE_URL is unreachable (see
`tests/integration/conftest.py`).
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.domain.entities import OutboxEvent
from app.domain.exceptions import TerminalDeliveryError
from app.domain.value_objects import OutboxEventType
from app.infrastructure.db.models.event_outbox import EventOutboxModel
from app.infrastructure.event.relay import (
    DeliveryFn,
    OutboxRelayResult,
    SessionFactory,
    run_outbox_relay,
)
from tests.integration.conftest import requires_postgres

pytestmark = requires_postgres

_BASE_DELAY_SECONDS = 5.0
_MAX_DELAY_SECONDS = 300.0
_JITTER_SECONDS = 5.0

# `event_outbox` is shared with the live stack (api/worker/beat), and the live
# API tests commit `campaign.run.started` rows asynchronously. Seeding every
# "should be claimable" row this far in the past keeps it ahead of anything a
# background writer commits mid-test (`claim_next_batch` orders by
# `available_after`, then `event_id`), so the seeded rows are always inside the
# relay's batch. Outcome assertions are then made per seeded row — via the
# recording transport below and the row's persisted state — never via the
# pass-global `claimed`/`delivered` counts, which legitimately include rows
# this test does not own.
_DUE_SKEW = timedelta(days=365)


def _recorder(
    inner: DeliveryFn | None = None,
) -> tuple[list[UUID], DeliveryFn]:
    """Wrap a delivery transport so a test can see exactly which event ids this
    pass (or this worker) actually handled."""
    seen: list[UUID] = []

    async def _transport(event: OutboxEvent) -> None:
        seen.append(event.id)
        if inner is not None:
            await inner(event)

    return seen, _transport


def _expected_first_retry_delay(event_id: UUID) -> float:
    """Reproduce the shared Phase 4-B3 formula for a first retry
    (post-claim `attempts == 1`, so the exponent is 0)."""
    exponent = min(max(1 - 1, 0), 30)
    cap = min(_BASE_DELAY_SECONDS * (2**exponent), _MAX_DELAY_SECONDS)
    digest = hashlib.sha256(str(event_id).encode()).digest()[:4]
    signed = int.from_bytes(digest, "big")
    half = int(_JITTER_SECONDS)
    jitter = signed % (2 * half + 1) - half
    return max(cap + jitter, 0.0)


async def _insert_event(
    db_session: AsyncSession,
    *,
    tag: str,
    now: datetime,
    event_id: UUID | None = None,
    event_type: str = OutboxEventType.CAMPAIGN_RUN_STARTED.value,
    status: str = "pending",
    attempts: int = 0,
    max_attempts: int = 10,
    available_after: datetime | None = None,
    next_retry_at: datetime | None = None,
) -> UUID:
    """Insert one outbox row inside the caller's open transaction."""
    row = EventOutboxModel(
        event_id=event_id or uuid4(),
        event_type=event_type,
        schema_version=1,
        organization_id=None,
        project_id=None,
        schedule_id=None,
        autonomous_run_id=None,
        occurred_at=now,
        payload={"tag": tag},
        created_at=now,
        scan_id=None,
        specversion="1.0",
        available_after=available_after if available_after is not None else now - _DUE_SKEW,
        status=status,
        attempts=attempts,
        max_attempts=max_attempts,
        last_error=None,
        next_retry_at=next_retry_at,
        delivered_at=None,
    )
    db_session.add(row)
    await db_session.flush()
    return row.event_id


async def _fetch_row(session_factory: SessionFactory, event_id: UUID) -> EventOutboxModel:
    """Read a row through a fresh relay-owned session (`db_session` may
    hold stale identity-map state after its own commit followed by the
    relay's committed writes)."""
    async with session_factory() as session:
        result = await session.execute(
            select(EventOutboxModel).where(EventOutboxModel.event_id == event_id)
        )
        return result.scalars().one()


@pytest.fixture(autouse=True)
def _clean_event_outbox() -> None:
    """Give every test an empty event_outbox table.

    The relay COMMITS its passes and tests commit their seeded rows, so
    leftover rows would pollute exact-count and batch assertions across
    tests. Deleting all rows at the start of every test keeps the 4-B2
    suite hermetic without touching the shared db_session fixture.
    """

    async def _clean() -> None:
        engine = create_async_engine(str(get_settings().DATABASE_URL))
        try:
            async with engine.begin() as conn:
                await conn.execute(delete(EventOutboxModel))
        finally:
            await engine.dispose()

    asyncio.run(_clean())


@pytest_asyncio.fixture
async def session_factory() -> AsyncIterator[SessionFactory]:
    """A callable that opens the relay's own short-lived §13 sessions.

    `run_outbox_relay` creates and commits its requeue+claim and settle
    transactions through these sessions, so the shared `db_session`
    fixture (single transaction, rolled back) cannot drive it. A fresh
    engine pool matches what `specter.outbox_relay` passes in
    production.
    """
    engine = create_async_engine(str(get_settings().DATABASE_URL))
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)

    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_a_retryable_is_requeued_terminal_is_dead_lettered(
    db_session: AsyncSession,
    session_factory: SessionFactory,
) -> None:
    """Proof A — the 4-B3 classification: `RuntimeError` re-queues its
    event to `pending` with a deterministic `next_retry_at`; a
    `TerminalDeliveryError` dead-letters its event immediately."""
    now = datetime.now(UTC)
    retry_id = await _insert_event(db_session, tag="retry", now=now)
    terminal_id = await _insert_event(db_session, tag="terminal", now=now)
    await db_session.commit()

    async def _fail(event: OutboxEvent) -> None:
        if event.payload["tag"] == "terminal":
            raise TerminalDeliveryError("permanent failure")
        raise RuntimeError("boom")

    seen, _transport = _recorder(_fail)

    result = await run_outbox_relay(
        session_factory=session_factory,
        now=now,
        deliver=_transport,
    )

    assert isinstance(result, OutboxRelayResult)
    assert result.lost_race == 0
    # Both seeded rows were picked up by this pass; the classification itself is
    # asserted per row below (a concurrent writer's rows are irrelevant).
    assert {retry_id, terminal_id} <= set(seen)

    retry_row = await _fetch_row(session_factory, retry_id)
    assert retry_row.status == "pending"
    assert retry_row.attempts == 1
    assert retry_row.delivered_at is None
    assert retry_row.last_error is not None
    assert "RuntimeError: boom" in retry_row.last_error
    scheduled = _expected_first_retry_delay(retry_id)
    assert retry_row.next_retry_at == now + timedelta(seconds=scheduled)

    terminal_row = await _fetch_row(session_factory, terminal_id)
    assert terminal_row.status == "dead_letter"
    assert terminal_row.attempts == 1
    assert terminal_row.delivered_at is None
    assert terminal_row.next_retry_at is None
    assert terminal_row.last_error is not None
    assert "TerminalDeliveryError: permanent failure" in terminal_row.last_error


@pytest.mark.asyncio
async def test_b_retried_event_is_claimable_after_next_retry_at(
    db_session: AsyncSession,
    session_factory: SessionFactory,
) -> None:
    """Proof B — a re-queued event is skipped while `now` is before its
    `next_retry_at`, then claimed and delivered once a later pass runs
    at/past that watermark; the fresh claim bumps `attempts` again."""
    now = datetime.now(UTC)
    event_id = await _insert_event(db_session, tag="retry-me", now=now)
    await db_session.commit()

    async def _always_fail(event: OutboxEvent) -> None:
        raise RuntimeError("boom")

    first_seen, first_transport = _recorder(_always_fail)

    await run_outbox_relay(
        session_factory=session_factory,
        now=now,
        deliver=first_transport,
    )
    assert event_id in first_seen

    row = await _fetch_row(session_factory, event_id)
    assert row.status == "pending"
    assert row.attempts == 1
    assert row.next_retry_at is not None

    early_seen, early_transport = _recorder(_always_fail)

    await run_outbox_relay(
        session_factory=session_factory,
        now=row.next_retry_at - timedelta(milliseconds=1),
        deliver=early_transport,
    )
    # The seeded row is still inside its backoff window, so this pass must not
    # have touched it.
    assert event_id not in early_seen

    async def _deliver(event: OutboxEvent) -> None:
        return None

    retried_seen, retried_transport = _recorder(_deliver)

    await run_outbox_relay(
        session_factory=session_factory,
        now=row.next_retry_at + timedelta(seconds=1),
        deliver=retried_transport,
    )
    assert event_id in retried_seen

    done_row = await _fetch_row(session_factory, event_id)
    assert done_row.status == "delivered"
    assert done_row.attempts == 2
    assert done_row.delivered_at is not None
    assert done_row.next_retry_at is None
    assert done_row.last_error is not None


@pytest.mark.asyncio
async def test_c_max_attempts_boundary_dead_letters(
    db_session: AsyncSession,
    session_factory: SessionFactory,
) -> None:
    """Proof C — the attempt budget: `max_attempts=1` dead-letters on the
    first failure; `max_attempts=2` retries once, then dead-letters on
    the second pass."""
    now = datetime.now(UTC)
    one_id = await _insert_event(db_session, tag="one-shot", now=now, max_attempts=1)
    two_id = await _insert_event(db_session, tag="two-shot", now=now, max_attempts=2)
    await db_session.commit()

    async def _always_fail(event: OutboxEvent) -> None:
        raise RuntimeError("boom")

    first_seen, first_transport = _recorder(_always_fail)

    await run_outbox_relay(
        session_factory=session_factory,
        now=now,
        deliver=first_transport,
    )
    # `max_attempts=1` is exhausted, `max_attempts=2` is not: both were claimed
    # and delivered-to, and each row's fate is asserted below.
    assert {one_id, two_id} <= set(first_seen)

    one_row = await _fetch_row(session_factory, one_id)
    assert one_row.status == "dead_letter"
    assert one_row.attempts == 1
    assert one_row.next_retry_at is None

    two_row = await _fetch_row(session_factory, two_id)
    assert two_row.status == "pending"
    assert two_row.attempts == 1
    assert two_row.next_retry_at is not None

    second_seen, second_transport = _recorder(_always_fail)

    await run_outbox_relay(
        session_factory=session_factory,
        now=two_row.next_retry_at + timedelta(seconds=1),
        deliver=second_transport,
    )
    assert two_id in second_seen

    exhausted_row = await _fetch_row(session_factory, two_id)
    assert exhausted_row.status == "dead_letter"
    assert exhausted_row.attempts == 2
    assert exhausted_row.next_retry_at is None


@pytest.mark.asyncio
async def test_d_dead_letter_rows_are_excluded_from_claims(
    db_session: AsyncSession,
    session_factory: SessionFactory,
) -> None:
    """Proof D — a pre-existing `dead_letter` row is left untouched and
    never re-claimed; only the due `pending` row is delivered."""
    now = datetime.now(UTC)
    dead_id = await _insert_event(
        db_session,
        tag="already-dead",
        now=now,
        status="dead_letter",
        attempts=3,
        next_retry_at=None,
    )
    pending_id = await _insert_event(db_session, tag="live", now=now)
    await db_session.commit()

    seen, _transport = _recorder()

    result = await run_outbox_relay(
        session_factory=session_factory,
        now=now,
        deliver=_transport,
    )

    assert result.lost_race == 0
    assert result.retryable_failures == 0
    # Only the due row was claimable among the seeded ones.
    assert pending_id in seen
    assert dead_id not in seen

    dead_row = await _fetch_row(session_factory, dead_id)
    assert dead_row.status == "dead_letter"
    assert dead_row.attempts == 3
    assert dead_row.delivered_at is None

    pending_row = await _fetch_row(session_factory, pending_id)
    assert pending_row.status == "delivered"
    assert pending_row.attempts == 1
    assert pending_row.delivered_at is not None


@pytest.mark.asyncio
async def test_e_two_workers_have_a_single_claim_winner(
    db_session: AsyncSession,
) -> None:
    """Proof E — two concurrent relay workers with separate engines race
    one batch; `FOR UPDATE SKIP LOCKED` yields exactly one claim winner
    and the loser claims nothing."""
    now = datetime.now(UTC)
    event_id = await _insert_event(db_session, tag="race", now=now)
    await db_session.commit()

    engine_a = create_async_engine(str(get_settings().DATABASE_URL))
    engine_b = create_async_engine(str(get_settings().DATABASE_URL))
    factory_a = async_sessionmaker(bind=engine_a, expire_on_commit=False)
    factory_b = async_sessionmaker(bind=engine_b, expire_on_commit=False)

    seen_a, transport_a = _recorder()
    seen_b, transport_b = _recorder()

    try:
        results = await asyncio.gather(
            run_outbox_relay(session_factory=factory_a, now=now, deliver=transport_a),
            run_outbox_relay(session_factory=factory_b, now=now, deliver=transport_b),
        )
    finally:
        await engine_a.dispose()
        await engine_b.dispose()

    # Exactly one of the two workers won the seeded row: SKIP LOCKED handed it
    # to a single claimant, and `attempts == 1` below proves it was never
    # claimed twice. Which worker wins is not deterministic, so only the count
    # of winners is asserted.
    assert sum(event_id in seen for seen in (seen_a, seen_b)) == 1
    assert all(r.lost_race == 0 for r in results)
    assert all(r.retryable_failures == 0 for r in results)

    async with factory_a() as session:
        row = (
            (
                await session.execute(
                    select(EventOutboxModel).where(EventOutboxModel.event_id == event_id)
                )
            )
            .scalars()
            .one()
        )
    assert row.status == "delivered"
    assert row.attempts == 1
    assert row.delivered_at is not None


@pytest.mark.asyncio
async def test_f_retry_schedule_survives_restart(
    db_session: AsyncSession,
) -> None:
    """Proof F — a retryable failure persists `next_retry_at` in the DB;
    a fresh engine (process restart) sees the same schedule and completes
    the retry once `now` passes it."""
    now = datetime.now(UTC)
    event_id = await _insert_event(db_session, tag="durable", now=now)
    await db_session.commit()

    engine_first = create_async_engine(str(get_settings().DATABASE_URL))
    factory_first = async_sessionmaker(bind=engine_first, expire_on_commit=False)

    async def _always_fail(event: OutboxEvent) -> None:
        raise RuntimeError("boom")

    try:
        first_seen, first_transport = _recorder(_always_fail)
        await run_outbox_relay(
            session_factory=factory_first,
            now=now,
            deliver=first_transport,
        )
        assert event_id in first_seen

        row = await _fetch_row(factory_first, event_id)
        assert row.status == "pending"
        assert row.next_retry_at is not None
        retry_at = row.next_retry_at
    finally:
        await engine_first.dispose()

    engine_second = create_async_engine(str(get_settings().DATABASE_URL))
    factory_second = async_sessionmaker(bind=engine_second, expire_on_commit=False)

    try:
        persist_row = await _fetch_row(factory_second, event_id)
        assert persist_row.status == "pending"
        assert persist_row.attempts == 1
        assert persist_row.next_retry_at == retry_at

        async def _deliver(event: OutboxEvent) -> None:
            return None

        resumed_seen, resumed_transport = _recorder(_deliver)
        resumed = await run_outbox_relay(
            session_factory=factory_second,
            now=retry_at + timedelta(seconds=1),
            deliver=resumed_transport,
        )
        # The restart resumed this event's own schedule; whether the pass also
        # picked up unrelated rows is not this test's concern.
        assert event_id in resumed_seen
        assert resumed.lost_race == 0

        done_row = await _fetch_row(factory_second, event_id)
        assert done_row.status == "delivered"
        assert done_row.attempts == 2
        assert done_row.delivered_at is not None
    finally:
        await engine_second.dispose()
