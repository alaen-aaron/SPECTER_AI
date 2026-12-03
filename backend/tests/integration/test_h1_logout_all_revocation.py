"""
H1 security hotfix — logout-all access-token revocation, end to end.

Before this hotfix `POST /auth/logout-all` only revoked the hashed refresh
tokens in `sessions`. Access tokens are stateless JWTs, so an already-issued
access token kept working for the remainder of its `JWT_ACCESS_TTL_MIN`
(15 minutes) — "log out all devices" did not terminate a live session.

The fix adds a per-user `token_version`, embedded in the access token as `ver`
and compared against the stored value on every request. These tests drive the
REAL ASGI app against the REAL database (no fakes, no overrides), because the
whole point is that the revocation survives a real request/response cycle.

Covers the mission's required matrix:
  * access token works before logout-all
  * access token is rejected after logout-all
  * refresh token remains revoked after logout-all
  * an unrelated user's tokens stay valid
  * re-login issues a working token again (no permanent lockout)
  * ordinary authentication (no token / bad token) is unchanged
"""

from __future__ import annotations

from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.main import create_app

PASSWORD = "Str0ng-Passw0rd!23"
_EMAIL_DOMAIN = "h1-logout@example.com"

# Unique per run: an interrupted earlier run must not leave rows that make this
# file non-idempotent (a re-registration would answer 409).
_RUN = uuid4().hex[:10]


def _email(tag: str) -> str:
    return f"{tag}.{_RUN}.{_EMAIL_DOMAIN}"


@pytest_asyncio.fixture(autouse=True)
async def _dispose_cached_engine():
    """Dispose the process-wide cached engine after each test in THIS module.

    These tests drive the real app, so `get_db_session` resolves the
    `lru_cache`d `get_engine()` whose asyncpg pool outlives a single test —
    while pytest-asyncio gives each test a fresh event loop. A pooled
    connection minted on a previous (closed) loop then fails with "got Future
    attached to a different loop".

    Module-scoped on purpose: `tests/api/conftest.py` applies the same rule to
    the API package, and putting it at `tests/` root additionally re-orders
    loop teardown for the integration packages that build their own engines.
    """
    from app.infrastructure.db.session import get_engine, get_session_factory

    yield
    if get_engine.cache_info().currsize:
        await get_engine().dispose()
    get_session_factory.cache_clear()
    get_engine.cache_clear()


@pytest_asyncio.fixture
async def live_app():
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def _register_and_login(client: AsyncClient, email: str) -> tuple[str, str]:
    r = await client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD})
    assert r.status_code == 201, r.text
    return await _login(client, email)


async def _login(client: AsyncClient, email: str) -> tuple[str, str]:
    """Log in an EXISTING account.

    Deliberately not `register` + `login`: re-registering an existing address
    answers 409, which would mask what these tests are actually asserting.
    """
    r = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    body = r.json()
    return body["access_token"], body["refresh_token"]


async def _cleanup(*emails: str) -> None:
    if not emails:
        return
    engine = create_async_engine(str(get_settings().DATABASE_URL))
    try:
        async with engine.begin() as conn:
            # Auth routes write audit entries that FK to users, so clear them
            # (and the sessions that cascade) before deleting the users.
            await conn.execute(
                text(
                    "DELETE FROM audit_logs WHERE actor_id IN "
                    "(SELECT id FROM users WHERE email = ANY(:emails))"
                ),
                {"emails": list(emails)},
            )
            await conn.execute(
                text("DELETE FROM users WHERE email = ANY(:emails)"),
                {"emails": list(emails)},
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_logout_all_invalidates_already_issued_access_token(live_app):
    email = _email("victim")
    other = _email("bystander")
    client = live_app
    try:
        access, refresh = await _register_and_login(client, email)
        other_access, other_refresh = await _register_and_login(client, other)

        # --- BEFORE: the access token authenticates normally ----------------
        before = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access}"})
        assert before.status_code == 200, before.text

        # --- logout-all ----------------------------------------------------
        out = await client.post(
            "/api/v1/auth/logout-all", headers={"Authorization": f"Bearer {access}"}
        )
        assert out.status_code == 204, out.text

        # --- AFTER: the SAME access token must be rejected ------------------
        after = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access}"})
        assert (
            after.status_code == 401
        ), f"access token still valid after logout-all: {after.status_code} {after.text}"
        assert "revoked" in after.json()["detail"].lower()

        # --- the refresh token must stay revoked too -------------------------
        refreshed = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
        assert refreshed.status_code == 401, refreshed.text

        # --- an unrelated user must be unaffected ----------------------------
        other_me = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {other_access}"}
        )
        assert other_me.status_code == 200, other_me.text
        other_refreshed = await client.post(
            "/api/v1/auth/refresh", json={"refresh_token": other_refresh}
        )
        assert other_refreshed.status_code == 200, other_refreshed.text

        # --- re-login must work (no permanent lockout) ----------------------
        new_access, _ = await _login(client, email)
        again = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"}
        )
        assert again.status_code == 200, again.text
    finally:
        await _cleanup(email, other)


@pytest.mark.asyncio
async def test_logout_all_only_affects_the_calling_user(live_app):
    """Two independent logins for the SAME user: logout-all kills both, but a
    different user's token is untouched."""
    email = _email("multi")
    other = _email("multiother")
    client = live_app
    try:
        access_one, _ = await _register_and_login(client, email)
        # A second device for the SAME user: log in again (the account now exists).
        access_two, _ = await _login(client, email)
        other_access, _ = await _register_and_login(client, other)

        assert (
            await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access_one}"})
        ).status_code == 200
        assert (
            await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access_two}"})
        ).status_code == 200

        await client.post(
            "/api/v1/auth/logout-all",
            headers={"Authorization": f"Bearer {access_one}"},
        )

        for stale in (access_one, access_two):
            resp = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {stale}"})
            assert resp.status_code == 401, resp.text

        assert (
            await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {other_access}"})
        ).status_code == 200
    finally:
        await _cleanup(email, other)


@pytest.mark.asyncio
async def test_ordinary_authentication_behaviour_is_unchanged(live_app):
    """No token, a malformed token, and a wrong password must behave exactly as
    before the hotfix — the version check must not weaken anything."""
    email = _email("normal")
    client = live_app
    try:
        await client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD})

        no_token = await client.get("/api/v1/auth/me")
        assert no_token.status_code == 401
        assert "missing bearer token" in no_token.json()["detail"].lower()

        bad_token = await client.get(
            "/api/v1/auth/me", headers={"Authorization": "Bearer not-a-real-token"}
        )
        assert bad_token.status_code == 401
        assert "invalid" in bad_token.json()["detail"].lower()

        wrong_pw = await client.post(
            "/api/v1/auth/login", json={"email": email, "password": "wrong-password"}
        )
        assert wrong_pw.status_code == 401, wrong_pw.text
    finally:
        await _cleanup(email)


@pytest.mark.asyncio
async def test_token_version_increments_per_logout_all(live_app):
    email = _email("bump")
    client = live_app
    try:
        access, _ = await _register_and_login(client, email)
        for _ in range(2):
            await client.post(
                "/api/v1/auth/logout-all",
                headers={"Authorization": f"Bearer {access}"},
            )
            assert (
                await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access}"})
            ).status_code == 401
            access, _ = await _login(client, email)

        engine = create_async_engine(str(get_settings().DATABASE_URL))
        try:
            async with engine.connect() as conn:
                version = (
                    await conn.execute(
                        text("SELECT token_version FROM users WHERE email = :e"),
                        {"e": email},
                    )
                ).scalar_one()
        finally:
            await engine.dispose()
        assert version == 2
    finally:
        await _cleanup(email)
