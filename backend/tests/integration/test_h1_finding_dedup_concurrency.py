"""
H1 security hotfix — finding deduplication against real PostgreSQL.

These tests run against the live database (see `tests/integration/conftest.py`)
because the defect they cover is fundamentally a *database* constraint race:

- `findings.dedup_key` is `NOT NULL DEFAULT ''`, and the original
  `idx_findings_dedup` was `UNIQUE (project_id, dedup_key)` with NO predicate.
  So the very common case — creating a finding without an explicit dedup key —
  collided with every other keyless finding in the same project and raised
  `UniqueViolationError`, surfacing as an unhandled HTTP 500. Verified live
  before the fix: three consecutive keyless creates returned 201, 500, 500.

- With uniqueness constrained to a partial index (`WHERE dedup_key <> ''`), a
  genuine duplicate must instead resolve to the canonical existing finding,
  and that resolution has to be safe when several requests race. A
  SELECT-then-INSERT check is not: every racer would observe "absent" and then
  all but one would insert. This file therefore fires genuinely concurrent
  transactions at real PostgreSQL and asserts exactly one row survives.

Every test creates REAL organization/project rows because `findings.project_id`
carries a foreign key — random ids would trip the FK instead of exercising the
dedup path.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.domain.entities import Finding
from app.domain.value_objects import FindingStatus, Severity
from app.infrastructure.db.models.finding import FindingModel
from app.infrastructure.db.repositories.finding_repository import (
    SqlAlchemyFindingRepository,
)


def _engine():
    return create_async_engine(str(get_settings().DATABASE_URL))


async def _make_project() -> UUID:
    """Create a real (organization, project) pair and return the project id."""
    engine = _engine()
    org_id, project_id = uuid4(), uuid4()
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO organizations (id, name) VALUES (:i, 'h1-dedup-org')"),
                {"i": org_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO projects "
                    "(id, organization_id, name, state, tags, client_metadata) "
                    "VALUES (:i, :o, 'h1-dedup-project', 'draft', '[]'::jsonb, '{}'::jsonb)"
                ),
                {"i": project_id, "o": org_id},
            )
    finally:
        await engine.dispose()
    return project_id


async def _cleanup(*project_ids: UUID) -> None:
    """Findings cascade from projects, so removing the projects is enough."""
    if not project_ids:
        return
    engine = _engine()
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM findings WHERE project_id = ANY(:ids)"),
                {"ids": list(project_ids)},
            )
            await conn.execute(
                text("DELETE FROM projects WHERE id = ANY(:ids)"),
                {"ids": list(project_ids)},
            )
            await conn.execute(
                text(
                    "DELETE FROM organizations WHERE id NOT IN "
                    "(SELECT organization_id FROM projects) AND name = 'h1-dedup-org'"
                )
            )
    finally:
        await engine.dispose()


def _finding(project_id: UUID, *, dedup_key: str = "", title: str = "f") -> Finding:
    return Finding(
        id=uuid4(),
        project_id=project_id,
        title=title,
        severity=Severity.HIGH,
        status=FindingStatus.OPEN,
        description=None,
        cvss_score=None,
        dedup_key=dedup_key,
        created_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_two_findings_without_dedup_key_do_not_collide(db_session: AsyncSession):
    """The regression that made ordinary finding creation unusable."""
    project_id = await _make_project()
    try:
        repo = SqlAlchemyFindingRepository(db_session)
        first, created_first = await repo.add_or_get_by_dedup(_finding(project_id, title="a"))
        second, created_second = await repo.add_or_get_by_dedup(_finding(project_id, title="b"))
        await db_session.commit()

        assert created_first is True
        assert created_second is True, "an empty dedup_key must never deduplicate"
        assert first.id != second.id

        rows = (
            await db_session.execute(
                select(func.count())
                .select_from(FindingModel)
                .where(FindingModel.project_id == project_id)
            )
        ).scalar_one()
        assert rows == 2
    finally:
        await _cleanup(project_id)


@pytest.mark.asyncio
async def test_duplicate_dedup_key_returns_canonical_finding(db_session: AsyncSession):
    project_id = await _make_project()
    try:
        repo = SqlAlchemyFindingRepository(db_session)
        first, created_first = await repo.add_or_get_by_dedup(
            _finding(project_id, dedup_key="K", title="original")
        )
        dupe, created_dupe = await repo.add_or_get_by_dedup(
            _finding(project_id, dedup_key="K", title="attempted-overwrite")
        )
        await db_session.commit()

        assert created_first is True
        assert created_dupe is False
        assert dupe.id == first.id
        assert dupe.title == "original", "an existing finding must not be mutated by a dupe"
    finally:
        await _cleanup(project_id)


@pytest.mark.asyncio
async def test_dedup_is_scoped_per_project(db_session: AsyncSession):
    """Project boundaries are preserved: the same key in two projects is fine."""
    project_a, project_b = await _make_project(), await _make_project()
    try:
        repo = SqlAlchemyFindingRepository(db_session)
        _, created_a = await repo.add_or_get_by_dedup(_finding(project_a, dedup_key="K"))
        _, created_b = await repo.add_or_get_by_dedup(_finding(project_b, dedup_key="K"))
        await db_session.commit()

        assert created_a is True
        assert created_b is True
    finally:
        await _cleanup(project_a, project_b)


@pytest.mark.asyncio
async def test_concurrent_duplicate_inserts_produce_exactly_one_row():
    """THE concurrency test: 8 racing transactions, one dedup key.

    Each racing task opens its OWN session and commits independently, so the
    upsert has to be safe at the database level rather than relying on an
    in-process lock. A SELECT-then-INSERT would let every task observe "absent"
    and then all but one would fail on the unique index — the exact
    `UniqueViolationError` -> HTTP 500 this hotfix removes.
    """
    project_id = await _make_project()
    key = f"concurrent-{uuid4().hex[:12]}"
    workers = 8

    async def attempt(index: int) -> tuple[bool, str | None]:
        engine = _engine()
        try:
            factory = async_sessionmaker(bind=engine, expire_on_commit=False)
            async with factory() as session:
                repo = SqlAlchemyFindingRepository(session)
                try:
                    _, created = await repo.add_or_get_by_dedup(
                        _finding(project_id, dedup_key=key, title=f"racer-{index}")
                    )
                    await session.commit()
                    return created, None
                except Exception as exc:  # noqa: BLE001 - the assertion is the point
                    await session.rollback()
                    return False, f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            await engine.dispose()

    try:
        results = await asyncio.gather(*(attempt(i) for i in range(workers)))

        errors = [err for _, err in results if err]
        assert not errors, f"concurrent duplicate inserts raised: {errors}"

        created_flags = [created for created, _ in results]
        assert sum(created_flags) == 1, (
            f"exactly one racer must create the finding, got "
            f"{sum(created_flags)}: {created_flags}"
        )

        engine = _engine()
        try:
            async with engine.connect() as conn:
                count = (
                    await conn.execute(
                        select(func.count())
                        .select_from(FindingModel)
                        .where(
                            FindingModel.project_id == project_id,
                            FindingModel.dedup_key == key,
                        )
                    )
                ).scalar_one()
        finally:
            await engine.dispose()
        assert count == 1
    finally:
        await _cleanup(project_id)


@pytest.mark.asyncio
async def test_concurrent_keyless_inserts_all_succeed():
    """The other half of the regression: keyless findings must never conflict,
    even when created simultaneously."""
    project_id = await _make_project()
    workers = 6

    async def attempt(index: int) -> str | None:
        engine = _engine()
        try:
            factory = async_sessionmaker(bind=engine, expire_on_commit=False)
            async with factory() as session:
                repo = SqlAlchemyFindingRepository(session)
                try:
                    await repo.add_or_get_by_dedup(_finding(project_id, title=f"keyless-{index}"))
                    await session.commit()
                    return None
                except Exception as exc:  # noqa: BLE001
                    await session.rollback()
                    return f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            await engine.dispose()

    try:
        errors = [e for e in await asyncio.gather(*(attempt(i) for i in range(workers))) if e]
        assert not errors, f"concurrent keyless inserts raised: {errors}"

        engine = _engine()
        try:
            async with engine.connect() as conn:
                count = (
                    await conn.execute(
                        select(func.count())
                        .select_from(FindingModel)
                        .where(FindingModel.project_id == project_id)
                    )
                ).scalar_one()
        finally:
            await engine.dispose()
        assert count == workers
    finally:
        await _cleanup(project_id)


@pytest.mark.asyncio
async def test_unrelated_integrity_errors_are_not_swallowed(db_session: AsyncSession):
    """The upsert must only absorb its own dedup conflict.

    A nonexistent `project_id` violates the findings -> projects FK, which is a
    *different* constraint and must still propagate rather than being masked.
    """
    repo = SqlAlchemyFindingRepository(db_session)
    with pytest.raises(Exception) as excinfo:
        await repo.add_or_get_by_dedup(_finding(uuid4(), dedup_key="orphan", title="orphan"))
    await db_session.rollback()

    rendered = f"{type(excinfo.value).__name__}: {excinfo.value}"
    assert "IntegrityError" in rendered, f"expected an integrity error, got {rendered[:200]}"
    # Not the dedup index — that would mean the upsert ate an unrelated failure.
    assert "idx_findings_dedup" not in rendered
