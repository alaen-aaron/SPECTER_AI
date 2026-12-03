# SPECTER_AI — M7.5 Phase 4-B4 Delivery Adapter

## Status

Implementation and focused tests added. The existing uncommitted Phase 4-B3 work and security hotfixes were preserved.

## Scope delivered

- Added `DeliveryAdapter` protocol and `DeliveryResult` in `backend/app/infrastructure/event/delivery.py`.
- Added a CloudEvents-shaped `EventEnvelope` with the stable event id, type, source, timestamp, whitelisted payload, and optional project subject. Persistence-only delivery state is not exposed.
- Added `LoggingDeliveryAdapter` as the default Celery relay transport. No HTTP/webhook or network delivery was introduced.
- Kept the existing `deliver(OutboxEvent)` callback seam working for current integration callers; `run_outbox_relay` can now receive an adapter.
- Added focused unit tests for the envelope boundary and logging adapter result.

## Delivery contract

Delivery is at-least-once. Adapters must deduplicate repeated deliveries by `EventEnvelope.id`; the relay may retry after a timeout or worker crash even if a consumer already processed the event. Adapter failures continue through the Phase 4-B3 retry/backoff and dead-letter policy.

## Files changed by Phase 4-B4

- `backend/app/infrastructure/event/delivery.py` (new)
- `backend/app/infrastructure/event/relay.py`
- `backend/app/infrastructure/celery_app/tasks.py`
- `backend/tests/unit/test_outbox_delivery_adapter.py` (new)

No migration, API, webhook endpoint, HTTP client, or environment setting was added.

## Verification

Validation results:

- Host full suite (Python 3.11, Compose DB/API URLs set for host access): **1,032 passed, 5 failed, 65 skipped**. All five failures are executor integration checks: Docker Desktop could not expose the plugin container network namespace at the host PID used by `nsenter`; the executor failed closed as designed.
- Python 3.12 container suite: **1,022 passed, 15 failed, 2 warnings**. Eleven live API checks failed because this suite was run inside the API container while those tests target the host-mapped port 9002; the five executor failures include the same Docker Desktop namespace limitation. Host-facing API health checks subsequently passed.
- New adapter unit tests: **2 passed**.
- Backend-wide Ruff reported 38 existing violations; mypy reported 38 existing errors in 11 files. The adapter module has no reported Ruff or mypy errors. Focused Ruff and Black checks passed.
- Frontend lint and production build passed. `npm ci` reported 19 dependency advisories.
- Compose services, API/executor/frontend health endpoints, Celery worker ping, and migration head were checked. Worker and beat connect to Redis with the pinned Kombu version.
- The Windows doctor report now forces UTF-8 output so its Unicode status marks work with the default PowerShell code page; `scripts/doctor.py` passes without an encoding override.
