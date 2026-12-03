"""H1 security hotfix: per-user access-token version for logout-all revocation

Access tokens are stateless JWTs carrying only `sub`, `iat`, `exp`
(`infrastructure/security/jwt.py`), and `POST /auth/logout-all` only revoked
the hashed refresh tokens in `sessions`. An access token therefore remained
usable for its full `JWT_ACCESS_TTL_MIN` (15 min) after "log out every
device", so logout-all did not actually terminate an authenticated session
that a caller (or a stolen token) was still holding.

This revision adds `users.token_version`, an integer the access token carries
as the `ver` claim. `get_current_user` already loads the user row on every
request (membership is deliberately never trusted from the token), so the
check adds no query. `LogoutAllService` increments the value, which
invalidates every previously issued access token for that user at once.

Chosen over session-backed `jti` validation deliberately: `jti` would need a
per-request `sessions` lookup and a decision about which session an access
token belongs to, while `token_version` matches the "log out all devices"
semantics exactly (it is a whole-user revocation, not a per-session one) and
leaves ordinary token validation untouched.

Additive and safe: `NOT NULL DEFAULT 0`, server-defaulted, so existing rows
and existing tokens (which carry no `ver` claim and are read as `0`) keep
working unchanged.

Revision ID: b2c3d4e5f6a8
Revises: a1b2c3d4e5f7
Create Date: 2026-10-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b2c3d4e5f6a8"
down_revision: str | None = "a1b2c3d4e5f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "token_version",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "token_version")