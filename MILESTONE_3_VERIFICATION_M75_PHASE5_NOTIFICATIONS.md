# M7.5 Phase 5 — In-App Notifications (Backend)

**Status:** Implemented and verified  
**Date:** 2026-12-03  
**Scope:** Backend persistence, campaign event delivery, and REST endpoints. No notification UI was added.

## Delivered

- Added the `notifications` table and Alembic migration `c3d4e5f6a7b9`.
- The outbox relay now uses an in-app notification adapter for the four
  `campaign.run.*` lifecycle event types.
- Delivery creates one notice per **current project member**. A database
  uniqueness constraint on `(event_id, user_id)` makes relay retries idempotent.
- The notice contains a generic event-specific title/message and an autonomous
  run reference. It does not copy campaign error details or arbitrary event data
  into the user-facing message.
- Added project-scoped endpoints:
  - `GET /api/v1/projects/{project_id}/notifications` with pagination and an
    `unread_only` filter.
  - `POST /api/v1/projects/{project_id}/notifications/{notification_id}/read`.
- Both endpoints require project membership. Reads are filtered by the
  authenticated user; marking another member's notification returns 404.

## UI and activation

The frontend is still a shell with a health page. There is no graphical
notification list or read/unread control yet; these APIs are ready for a future
frontend phase.

Outbox relay execution remains gated by `OUTBOX_RELAY_ENABLED` (default
`false`). Enable it in the deployment environment and restart `worker`/`beat`
to start consuming campaign events. This avoids processing previously queued
outbox rows until an operator enables delivery.

## Verification

- Notification API authorization tests: **5 passed**.
- PostgreSQL delivery/repository integration: **1 passed**, covering recipient
  scoping, repeat-delivery deduplication, redaction, unread filtering, and
  marking a notice read.
- Full backend suite: **1,046 passed**, 2 pre-existing asyncpg cleanup warnings.
- Ruff and Black: passed on changed Python files.
- Mypy: existing baseline of 38 errors in 11 unrelated files; no notification
  module errors reported.
- Alembic migration applied; new revision is head.
- Docker Compose rebuilt and restarted `api`, `worker`, and `beat`.
- `scripts/doctor.py`: **PASS**; notification endpoints appear in live OpenAPI.

## Follow-up

Build a usable frontend, beginning with the core authorization → scan → finding
and evidence → report workflow. Then add notification visibility and the SRS
dashboard/attack-graph experiences. Webhooks, email, and WebSocket delivery are
not part of this backend phase.
