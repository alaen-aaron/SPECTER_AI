# SPECTER_AI — M7.5 Phase 4-B3 Verification Package

**Outbox Relay Retry/Backoff, Terminal Dead-Letter, Durable State, Concurrency, Idempotency & Observability**
**Status:** COMPLETE — awaiting approval. All deliverables validated against a real Postgres instance (host-native, no backend compose service). **Nothing committed/pushed/tagged.**

---

## 1. Objective & Scope

Complete M7.5 **Phase 4-B3** (§13-f/§20 of `MILESTONE_3_ARCHITECTURE_M75_PHASE4B.md`): the §20 retry/backoff, dead-letter, metrics and scheduling machinery for the outbox — plus **diagnose and deterministically fix** the order-dependent outbox integration-test failure (`test_f_retry_schedule_survives_restart`, and `test_c_claim_excludes_future_available_after`).

- **In scope:** deterministic jittered exponential backoff, terminal classification (`TerminalDeliveryError` / exhausted `max_attempts` → dead-letter), durable retry state in the DB, lease/claim concurrency (`FOR UPDATE SKIP LOCKED`, single claim winner, lost-race handling), idempotent settlement, outbox gauges + run metrics, and the config/task wiring.
- **Hard constraint honoured:** production claim semantics are **global and unchanged**. `claim_next_batch` still fire-locks the oldest due batch across the whole table. Only the *tests* were made deterministic; no production behaviour was weakened to obtain a green run.

## 2. Environment Note (important for reproduction)

`DATABASE_URL` in both `backend/app/core/config.py`'s default and the root `.env` points at the Docker-internal host `postgres`, which **does not resolve from the Windows host**. `tests/integration/conftest.py` probes reachability **at import time** and *silently skips* every integration test when it fails.

Therefore running the integration suite host-native **requires** an explicit override:

```powershell
$env:DATABASE_URL="postgresql+asyncpg://specter:specter@localhost:5432/specter"
cd backend; python -m pytest -q
```

Without it the outbox tests report `skipped`, not `passed` — a silent false green.

## 3. B3 Implementation — Audited & Verified

Pre-existing uncommitted work was audited against §20 and confirmed complete; only the tests required repair.

| Requirement | Implementation | Verified |
|---|---|---|
| Deterministic backoff | `RetryPolicy` + `_retry_delay_seconds()` (`relay.py:52-122`): `base·2^(attempts-1)`, clamped by `_MAX_BACKOFF_EXPONENT=30` and `max_delay`; jitter is a SHA-256 of the event id, so it is stable across restarts/workers and needs no RNG | B3 Proof A, F |
| Terminal dead-letter | `TerminalDeliveryError` or `attempts >= max_attempts` → `mark_failed(retry_at=None)` (`relay.py:264-273`) | B3 Proof A, C, D |
| Retryable re-queue | `mark_failed(retry_at=now+delay)` (`relay.py:275-283`) | B3 Proof A, B, F |
| Durable state | `next_retry_at`/`last_error`/`attempts` persisted and re-read by a fresh engine | B3 Proof F |
| Leases | `requeue_expired` + `DEFAULT_LEASE`; no-lease claim sets watermark `NULL` | B1 B–D, G, H |
| Concurrency | `FOR UPDATE SKIP LOCKED`; single winner; `OutboxTransitionError` → `lost_race`, row left untouched (`relay.py:284-291`) | B1 Q; B3 Proof E |
| Idempotency | `mark_*` reject non-`delivering` rows | B1 K, N |
| Observability | counters `outbox_relay_runs_total`, `..._events_{processed,delivered,dead_lettered,retryable_failed,lost_race}_total`; gauges `in_flight`/`pending`/`oldest_pending_age_seconds`; histogram `run_duration_seconds`. Gauge publish is best-effort and never fails the pass | `relay.py:140-162, 299-302` |
| Config | `OUTBOX_RELAY_RETRY_{BASE,MAX}_DELAY_SECONDS`, `..._JITTER_SECONDS`; injected by `tasks.py` into `RetryPolicy` | relay/task wiring |

**Schema:** unchanged by 4-B3. Alembic head remains `b2c3d4e5f6a8` (verified live).

## 4. Root Cause of the Flaky Tests (the actual deliverable)

### Symptom
Two integration tests failed intermittently, only in whole-suite runs, never in isolation:

- `tests/integration/test_m75_phase4b3_outbox_relay_integration.py::test_f_retry_schedule_survives_restart` — `assert resumed.claimed == 1` → `assert 2 == 1`
- `tests/integration/test_m75_phase4b1_event_outbox_delivery_integration.py::test_c_claim_excludes_future_available_after` — `assert [e.id for e in claimed] == [due]`

### Investigation
Each of the three outbox modules already carries an autouse `_clean_event_outbox` fixture that deletes every row at the **start** of each test. That guarantees a clean *starting* state — so seeding foreign rows beforehand does **not** reproduce the bug (verified: 29 passed after seeding 3 claimable rows). The hypothesis "stale rows from a previous test" was **disproven**.

The real cause is **concurrent writes during** a test:

1. `event_outbox` is a **single shared table**. The suite runs against the same Postgres the live stack (`api`/`worker`/`beat`) writes to.
2. The live API tests (`test_m74_*`, `test_m75_phase1_live`) drive real campaign/schedule flows; the worker settles them **asynchronously**, committing `campaign.run.started` outbox rows that land *between* a test's cleanup and its assertion.
3. Every failing assertion was a **global** assertion over `claim_next_batch` / `run_outbox_relay` output — exact list equality, `len(claimed) == N`, or `result.claimed == N`. Production claiming is **intentionally** global, so any concurrently-committed due row legitimately joins the batch and breaks the assertion.

This is a **test defect**, not a production defect. Production's global, oldest-first, `SKIP LOCKED` claim is correct and was left untouched.

### Deterministic reproduction
Because the live worker's timing is not controllable, reproduction used a background writer committing a claimable `campaign.run.started` row every 100 ms against the same table (a pooled engine, mimicking beat/worker). This reproduced **both** reported failures on the first run, plus `test_b_claim_transitions_pending_to_delivering_and_bumps_attempts`:

```
FAILED .../test_m75_phase4b1_...::test_b_claim_transitions_pending_to_delivering_and_bumps_attempts
FAILED .../test_m75_phase4b3_...::test_f_retry_schedule_survives_restart
2 failed, 22 passed
```

### Fix (tests only, two complementary parts)

Applied identically to `test_m75_phase4b1_…`, `test_m75_phase4b2_…` and `test_m75_phase4b3_…`:

1. **Guarantee the seeded rows are always claimed.** `_insert_event` now defaults `available_after` to `now - _DUE_SKEW` (`_DUE_SKEW = 365 days`). Since `claim_next_batch` orders by `available_after` then `event_id`, seeded rows sort ahead of anything a background writer commits mid-test, so they can never be squeezed out of the batch by `limit`.
2. **Assert only on rows the test owns.** Global equality/count assertions were replaced with:
   - membership/exclusion over the **seeded ids** (`assert due in claimed_ids`, `assert not_yet not in claimed_ids`);
   - a `_recorder()` wrapper around the injected transport, so a test observes **exactly which event ids its own pass handled**, per worker — replacing assertions on pass-global `claimed`/`delivered`/`retryable_failures` counters;
   - whole-table `select(EventOutboxModel)` reads narrowed to `event_id.in_(seeded)`.

The tests keep their original strength — often stronger, since outcomes are now asserted per row (status, `attempts`, `next_retry_at`, `last_error`, `delivered_at`) rather than inferred from batch aggregates. The one ordering test (`test_f_claim_orders_by_available_after_then_event_id`) filters the batch to the seeded ids and still asserts their **exact relative order**, which is its actual intent.

**Deliberately not done:** no production claim semantics were changed; no shared `event_outbox` rows were deleted to obtain a green run; no unrelated files were touched.

## 5. Verification Results

| Check | Result |
|---|---|
| Full suite (`pytest -q`) | **1037 passed**, 2 warnings — matches the H3 baseline |
| B1+B2+B3 modules, quiet DB | **29 passed** |
| B1+B2+B3 under concurrent writer (0.3 s) | **29 passed** |
| B1+B2+B3 under concurrent writer (0.1 s), 5 consecutive runs | **29 passed** ×5 (failed immediately pre-fix) |
| B1 alone under concurrent writer | **18 passed** |
| `ruff check` on the 3 changed files | clean |
| `ruff format --check` on the 3 changed files | clean |
| `mypy app` | 38 errors — unchanged pre-existing baseline; **0** in `relay.py`, `event_outbox_repository.py`, `exceptions.py`, `config.py`, `tasks.py` |
| Alembic head | `b2c3d4e5f6a8` |

**Noted, unrelated:** one full-suite run failed `tests/integration/test_executor_service_integration.py::test_plugin_container_runs_as_non_root`. It passes in isolation and passed on re-run; it spawns a container through the live executor service and is subject to Docker/timing flakiness. It is **not** connected to the outbox work and was left untouched.

## 6. Change Surface

Production code was **audited but not modified** by this task — only the three outbox integration test files changed:

```
backend/tests/integration/test_m75_phase4b1_event_outbox_delivery_integration.py  (+72 -42)
backend/tests/integration/test_m75_phase4b2_outbox_relay_integration.py            (+91 -30)
backend/tests/integration/test_m75_phase4b3_outbox_relay_integration.py            (scoped assertions; untracked)
```

All pre-existing uncommitted H1/H2/H3 and B3 work is preserved and untouched (verified by diffing the worktree against a pre-task snapshot).

## 7. Residual State

The `event_outbox` table holds 3 rows (1 `delivered`, 2 `pending`) written by the live API tests and the concurrent-writer harness. These were **left in place**, not deleted.