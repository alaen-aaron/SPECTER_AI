"""SQLAlchemy implementation of `FindingRepository` (Milestone 4C)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession as SqlAsyncSession

from app.domain.entities import Finding
from app.domain.value_objects import FindingStatus, Severity
from app.infrastructure.db.models.finding import FindingModel


def _to_entity(row: FindingModel) -> Finding:
    return Finding(
        id=row.id,
        project_id=row.project_id,
        title=row.title,
        severity=Severity(row.severity),
        status=FindingStatus(row.status),
        description=row.description,
        asset_id=row.asset_id,
        cvss_score=float(row.cvss_score) if row.cvss_score is not None else None,
        dedup_key=row.dedup_key or "",
        created_at=row.created_at,
        enrichment=dict(row.enrichment) if row.enrichment else None,
    )


class SqlAlchemyFindingRepository:
    def __init__(self, session: SqlAsyncSession) -> None:
        self._session = session

    def _to_model(self, finding: Finding) -> FindingModel:
        return FindingModel(
            id=finding.id,
            project_id=finding.project_id,
            title=finding.title,
            description=finding.description,
            severity=finding.severity.value,
            status=finding.status.value,
            cvss_score=finding.cvss_score,
            dedup_key=finding.dedup_key,
            asset_id=finding.asset_id,
            enrichment=finding.enrichment,
        )

    async def add(self, finding: Finding) -> None:
        self._session.add(self._to_model(finding))
        await self._session.flush()

    async def add_or_get_by_dedup(self, finding: Finding) -> tuple[Finding, bool]:
        """H1 — insert a finding, or return the canonical existing one.

        `dedup_key` is opt-in: `idx_findings_dedup` is a PARTIAL unique index
        (`WHERE dedup_key <> ''`), so only a non-empty key deduplicates. An
        empty key means "this is a distinct finding" and takes a plain insert
        with no conflict target at all.

        For a non-empty key this is a single `INSERT ... ON CONFLICT ...
        DO UPDATE ... RETURNING` statement. Two concurrent requests for the
        same key are therefore serialized by the index itself and exactly one
        row exists afterwards — the check-then-insert pattern this replaces
        raised `UniqueViolationError` and surfaced as an unhandled HTTP 500.

        `DO UPDATE SET dedup_key = EXCLUDED.dedup_key` is deliberately a
        self-assignment: it takes the same row lock a `DO NOTHING` conflict
        would, but still RETURNS the row, so the canonical existing finding is
        available without a second round-trip. Every other column is left
        untouched, preserving existing finding semantics.

        Returns `(finding, created)` where `created` is False when the
        canonical row pre-existed. Genuinely unrelated integrity errors (a bad
        FK, a length violation, ...) are NOT caught here and still propagate.
        """
        if not finding.dedup_key:
            self._session.add(self._to_model(finding))
            await self._session.flush()
            return finding, True

        insert_stmt = pg_insert(FindingModel).values(
            id=finding.id,
            project_id=finding.project_id,
            title=finding.title,
            description=finding.description,
            severity=finding.severity.value,
            status=finding.status.value,
            cvss_score=finding.cvss_score,
            dedup_key=finding.dedup_key,
            asset_id=finding.asset_id,
            enrichment=finding.enrichment,
        )
        # `insert_stmt` must be bound before `insert_stmt.excluded` is readable,
        # so the conflict clause is applied as a second step.
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[FindingModel.project_id, FindingModel.dedup_key],
            # MUST textually match the DDL predicate of the partial index
            # (`WHERE dedup_key <> ''`) created by migration a1b2c3d4e5f7.
            # Expressing it as `FindingModel.dedup_key != ""` renders a bind
            # parameter, which PostgreSQL cannot match against an index
            # predicate at plan time -- it raises
            # "there is no unique or exclusion constraint matching the ON
            # CONFLICT specification" (observed live, intermittently).
            index_where=text("dedup_key <> ''"),
            set_={"dedup_key": insert_stmt.excluded.dedup_key},
        ).returning(FindingModel)
        result = await self._session.execute(upsert_stmt)
        row = result.scalar_one()
        await self._session.flush()
        stored = _to_entity(row)
        return stored, stored.id == finding.id

    async def get(self, finding_id: UUID) -> Finding | None:
        row = await self._session.get(FindingModel, finding_id)
        return _to_entity(row) if row else None

    async def list_for_project(
        self,
        project_id: UUID,
        severity: Severity | None = None,
        limit: int = 20,
        cursor: datetime | None = None,
    ) -> list[Finding]:
        stmt = select(FindingModel).where(FindingModel.project_id == project_id)
        if severity is not None:
            stmt = stmt.where(FindingModel.severity == severity.value)
        if cursor is not None:
            stmt = stmt.where(FindingModel.created_at < cursor)
        stmt = stmt.order_by(FindingModel.created_at.desc()).limit(limit + 1)
        result = await self._session.execute(stmt)
        return [_to_entity(row) for row in result.scalars().all()]

    async def get_by_dedup_key(
        self, project_id: UUID, dedup_key: str
    ) -> Finding | None:
        stmt = select(FindingModel).where(
            FindingModel.project_id == project_id,
            FindingModel.dedup_key == dedup_key,
        )
        result = await self._session.execute(stmt)
        row = result.scalar_one_or_none()
        return _to_entity(row) if row else None

    async def update_status(self, finding_id: UUID, status: FindingStatus) -> None:
        from sqlalchemy import update

        stmt = (
            update(FindingModel)
            .where(FindingModel.id == finding_id)
            .values(status=status.value)
        )
        await self._session.execute(stmt)
        await self._session.flush()
