"""H1 security hotfix: make finding dedup_key uniqueness partial

`idx_findings_dedup` was `UNIQUE (project_id, dedup_key)` with NO predicate,
but `findings.dedup_key` is `NOT NULL DEFAULT ''`. Every finding created
without an explicit dedup key therefore collided with every other one in the
same project, so the second such insert raised
`UniqueViolationError: duplicate key value violates unique constraint
"idx_findings_dedup"` and surfaced to the client as an unhandled HTTP 500.

Verified live before this revision: three consecutive
`POST /projects/{id}/findings` calls with no `dedup_key` returned
201, 500, 500.

The common case (no dedup key at all) was the broken case; dedup was supposed
to be opt-in. This revision makes the constraint express that intent:

- `UNIQUE (project_id, dedup_key) WHERE dedup_key <> ''`

Findings with an empty dedup key are now unconstrained (each is its own
finding), while explicit dedup keys keep exactly-once-per-project semantics.
The partial predicate is what makes the repository upsert
(`ON CONFLICT (project_id, dedup_key) WHERE dedup_key <> ''`) target this
index specifically, so genuinely-unrelated integrity errors are still raised
rather than swallowed.

Data safety: before creating the index this revision removes any duplicate
`(project_id, dedup_key)` rows that a plain-index world could have accumulated
only if the index had not existed. Because the old index DID exist, no such
duplicates can be present, so the cleanup is a no-op safety net; it keeps only
the earliest row per key (lowest `created_at`, then lowest `id`) and is
skipped entirely when the table is empty.

Revision ID: a1b2c3d4e5f7
Revises: f3a4b5c6d7e8
Create Date: 2026-10-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f7"
down_revision: str | None = "f3a4b5c6d7e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Safety net: collapse any duplicate (project_id, dedup_key) pairs,
    # keeping the earliest finding. The pre-existing unique index makes this a
    # no-op in practice, but it guarantees the partial index can be created
    # even on a database where the old index had been dropped manually.
    op.execute(
        """
        DELETE FROM findings a
        USING findings b
        WHERE a.project_id = b.project_id
          AND a.dedup_key = b.dedup_key
          AND a.dedup_key <> ''
          AND (a.created_at, a.id) > (b.created_at, b.id)
        """
    )

    op.drop_index("idx_findings_dedup", table_name="findings")
    op.create_index(
        "idx_findings_dedup",
        "findings",
        ["project_id", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("dedup_key <> ''"),
    )


def downgrade() -> None:
    op.drop_index("idx_findings_dedup", table_name="findings")
    op.create_index(
        "idx_findings_dedup",
        "findings",
        ["project_id", "dedup_key"],
        unique=True,
    )