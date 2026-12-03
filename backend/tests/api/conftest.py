"""
Fixtures for the API-level test packages (`tests/api`).

These tests drive the real ASGI app through `httpx.ASGITransport` with
service/repository fakes injected via `app.dependency_overrides`. They
still run *inside the same process* as everything else, so any dependency
left un-overridden resolves the process-wide singletons in
`app.infrastructure.db.session` — notably the `lru_cache`d engine.

That engine's asyncpg connection pool outlives an individual test, while
pytest-asyncio creates a fresh event loop per test. A pooled connection
minted on a previous (now closed) loop gets checked out on the new one,
which surfaces as a nondeterministic
``RuntimeError: got Future attached to a different loop`` raised during
the *next* test's teardown — i.e. it blames an innocent test.

`tests/integration/conftest.py` already avoids this by building its own
throwaway engine; this fixture does the equivalent for API tests by
disposing the cached engine in-loop after each test.

Scoped to `tests/api` on purpose: making it autouse at `tests/` root also
re-orders event-loop teardown for the integration tests, which rely on the
default loop lifecycle.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest_asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_cached_engine() -> AsyncIterator[None]:
    """Dispose the process-wide cached engine after every API test."""
    from app.infrastructure.db.session import get_engine, get_session_factory

    yield
    if get_engine.cache_info().currsize:
        await get_engine().dispose()
    get_session_factory.cache_clear()
    get_engine.cache_clear()
