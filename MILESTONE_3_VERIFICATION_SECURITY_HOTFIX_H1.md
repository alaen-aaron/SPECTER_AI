# SPECTER_AI — SECURITY HOTFIX H1

## Cross-Project IDOR, Evidence Authorization & Critical API Defects

**Status:** Complete — implemented, live-verified, left uncommitted for review.
**Base commit:** `01399d9` (`feat(m75): OUTBOX_RELAY_ENABLED-gated outbox relay beat task (Phase 4-B2)`)
**Branch:** `main`
**Date:** 2026-10-10
**Scope note:** M7.5.4-B3/B4 were **not** started. The pre-existing uncommitted Phase 4-B3 work (`relay.py`, `event_outbox_repository.py`, `tasks.py`, `core/config.py`, `test_m75_phase4b3_*.py`, …) was left untouched and is not claimed by this hotfix.

---

## 1. Executive summary

A full-stack test had reported two cross-project IDOR defects. Both were **confirmed and fixed**, and both were **worse than reported**:

| # | Reported | Actually found | Severity |
|---|---|---|---|
| 1 | Workflow IDOR via `?project_id=` | **Confirmed, 12 routes** (not 5 probes) | **Critical** |
| 2 | Evidence content leak via `?finding_id=` | **Confirmed** — metadata + content | **Critical** |
| 3 | Duplicate `dedup_key` → HTTP 500 | **Far worse**: *any* two keyless findings in a project → 500 | **High** |
| 4 | `logout-all` doesn't revoke access tokens | **Confirmed** | **High** |
| 5 | `POST /ai/prompts` returns 200 | Confirmed (+ `POST /ai/context-memory`) | Low |
| 6 | 404 masked as 403 | Confirmed | Low |
| 7 | Dead `session=None` provider | Confirmed, removed | Low |

Two corrections to the incoming report, established from source rather than assumption:

* **`authorization.py` was never vulnerable.** Its router declares `prefix="/projects/{project_id}"`, so `project_id` binds from the **path**, not a query param. A naive grep missed the prefix. Verified live and guarded by new regression tests.
* **The affected-route count is 12, not 5**, and was derived mechanically from FastAPI's own dependency graph rather than from the demonstrated probes.

Live result: **44/44 attack probes passed. Full suite: 1013 passed / 0 failed** (baseline 978 + 35 new). Ruff and mypy both returned to their exact baselines (38 each).

---

## 2. Confirmed vulnerabilities and root causes

### 2.1 Workflow cross-project IDOR (Critical)

`require_project_role()` declares a `project_id` parameter. FastAPI binds such a parameter from the **path** when the path contains `{project_id}` and otherwise resolves it as a **query parameter**.

Twelve workflow routes are keyed by a resource id with no `{project_id}` segment, so the membership check ran against a **caller-supplied** project while the handler loaded a **different** resource by id:

```
caller --(query ?project_id=<project they belong to>)--> membership check PASSES
       --(path /workflows/{workflow_id})-------------> handler loads someone else's workflow
```

Proven live before the fix (user A, member of Project A only, against user B's resources in Project B):

```
GET    /workflows/{B}          ?project_id=<A>  → 200  {"name":"SECRET-WF-B", ...}
PATCH  /workflows/{B}          ?project_id=<A>  → 200  renamed to "HIJACKED-BY-A"
DELETE /workflows/{B}          ?project_id=<A>  → 204  destroyed
DELETE /workflows/steps/{B}    ?project_id=<A>  → 204  destroyed
```

### 2.2 Evidence cross-project IDOR (Critical)

`GET /evidence/{evidence_id}` and `/evidence/{evidence_id}/download` used `require_finding_view_permission()`, which binds `finding_id`. On those routes `finding_id` is not in the path, so the caller chose which finding's project gated access to an evidence record they could name directly:

```
GET /evidence/{B's evidence}/download?finding_id={A's own finding}
  → 200  "TOP SECRET EVIDENCE OF PROJECT B"
```

Content **and** metadata (`storage_pointer`, `content_hash`) were disclosed.

### 2.3 Finding dedup — 500 on the *common* path (High)

`findings.dedup_key` is `NOT NULL DEFAULT ''` and `idx_findings_dedup` was `UNIQUE (project_id, dedup_key)` with **no predicate**. So every keyless finding collided with every other keyless finding in the project. Dedup was supposed to be opt-in; instead it was mandatory.

Proven live before the fix — three ordinary findings, no `dedup_key`:

```
POST /projects/{id}/findings  →  201
POST /projects/{id}/findings  →  500   UniqueViolationError: idx_findings_dedup
POST /projects/{id}/findings  →  500
```

### 2.4 Logout-all did not revoke access tokens (High)

Access tokens are stateless JWTs carrying only `sub`/`iat`/`exp`. `LogoutAllService` revoked only hashed refresh tokens in `sessions`, so an issued access token stayed valid for the full `JWT_ACCESS_TTL_MIN` (15 min).

Proven live before the fix: `GET /auth/me` → `200` with the exact token logout-all had just revoked.

### 2.5 Out-of-scope defect discovered and PROVEN (not fixed)

`POST /ai/risk-scores` takes `body.finding_id` but authorizes only the **query** `project_id`, and the handler never checks the finding's project. Proven live during this hotfix:

```
A → POST /ai/risk-scores?project_id=<A>  {"finding_id": "<B's finding>"}
  → 200  {"finding_id":"909f6b7a-...","base_score":9.5,"effective_score":9.5,...}
```

Same defect class as P0, in `ai_engine.py`. Deliberately **not** patched — outside the stated hotfix scope and "do not refactor unrelated authorization code". See §15.

---

## 3. Routes audited and fixed

Audited **141** `/api/v1` routes by walking each route's FastAPI dependency tree and flagging any permission dependency that resolves a resource-owner parameter (`project_id`, `finding_id`, …) that the route path does not bind.

**Before: 24 flagged. After: 11 flagged (all AI-engine, see §15).**

### 3.1 Fixed — workflows (12)

| Method | Path | New dependency |
|---|---|---|
| GET | `/workflows/{workflow_id}` | `require_project_role_for_workflow()` |
| PATCH | `/workflows/{workflow_id}` | `require_project_role_for_workflow()` |
| DELETE | `/workflows/{workflow_id}` | `require_project_role_for_workflow()` |
| POST | `/workflows/{workflow_id}/activate` | `require_project_role_for_workflow()` |
| POST | `/workflows/{workflow_id}/archive` | `require_project_role_for_workflow()` |
| POST | `/workflows/{workflow_id}/steps` | `require_project_role_for_workflow()` |
| GET | `/workflows/{workflow_id}/steps` | `require_project_role_for_workflow()` |
| GET | `/workflows/{workflow_id}/executions` | `require_project_role_for_workflow()` |
| PATCH | `/workflows/steps/{step_id}` | `require_project_role_for_workflow_step()` |
| DELETE | `/workflows/steps/{step_id}` | `require_project_role_for_workflow_step()` |
| GET | `/workflow-executions/{execution_id}` | `require_project_role_for_workflow_execution()` |

*Deliberately unchanged (already correct, preserved per brief):*
- `POST /workflows/{workflow_id}/execute` — uses `require_workflow_execution_permission()` (resource-first)
- `DELETE /workflow-executions/{execution_id}` — uses `require_workflow_execution_permission_for_execution()` (resource-first)
- `POST/GET /projects/{project_id}/workflows` — `project_id` binds from the path

### 3.2 Fixed — evidence (2)

| Method | Path | New dependency |
|---|---|---|
| GET | `/evidence/{evidence_id}` | `require_evidence_view_permission()` |
| GET | `/evidence/{evidence_id}/download` | `require_evidence_view_permission()` |

*Unchanged (correct — `finding_id` binds from the path):* `POST/GET /findings/{finding_id}/evidence`.

### 3.3 Audited, unchanged — authorization records (3)

`POST/GET /projects/{project_id}/authorization` and `POST /projects/{project_id}/scope-check` bind `project_id` from the **router prefix**. Never vulnerable; now covered by regression tests to prevent regression.

---

## 4. Resource-first authorization design

Four new dependencies in `backend/app/api/v1/deps.py`, each following the pattern already established by `require_project_role_for_target` / `_for_asset` / `_for_run` / `_for_action`:

```
addressed resource  ->  owning project  ->  membership check  ->  optional role gate
```

```python
def require_project_role_for_workflow(*allowed_roles: ProjectRole):
    async def _checker(workflow_id, current_user, workflow_service, project_service):
        workflow = await workflow_service.get(workflow_id)          # resource is authoritative
        member = await project_service.require_member(workflow.project_id, current_user.id)
        if allowed_roles and member.role not in allowed_roles:
            raise InsufficientPermissionError(...)
        return member
    return _checker
```

Design decisions:

- **Steps are authorized through their parent workflow** (`step → workflow → project`), never independently — mirroring `require_project_role_for_action`.
- **Executions are verified twice**: the execution carries a denormalized `project_id`; the parent workflow is treated as authoritative and a mismatch is reported as `WorkflowExecutionNotFoundError` (defense in depth, same shape as `require_project_role_for_action`).
- **A missing step id raises 404**, not 403 — otherwise it would fall through to a membership check. Added `WorkflowStepNotFoundError` → `(404, "workflow-step-not-found")`.
- **A caller-supplied `?project_id=` is now simply ignored** on these routes; it is no longer part of the authorization decision.
- All existing role gates and response codes preserved.

---

## 5. Evidence authorization fix

`Evidence` has no `project_id`; its authoritative chain is **evidence → finding → project**:

```python
def require_evidence_view_permission():
    async def _checker(evidence_id, current_user, evidence_service, finding_service, project_service):
        evidence = await evidence_service.get(evidence_id)
        finding  = await finding_service.get(evidence.finding_id)
        return await project_service.require_member(finding.project_id, current_user.id)
    return _checker
```

Both metadata and download are covered (they shared the same dependency). Verified live that passing a *legitimately owned* `finding_id`, the *victim's own* `finding_id`, or no `finding_id` at all are all denied with no content or metadata disclosure.

---

## 6. Finding deduplication behaviour

**Schema** — `a1b2c3d4e5f7`, making the constraint express the original intent:

```sql
UNIQUE (project_id, dedup_key) WHERE dedup_key <> ''
```

- Empty `dedup_key` (the common case) → **no constraint**, every finding is distinct.
- Non-empty key → exactly-once per project.

The migration includes a defensive de-duplication `DELETE` before creating the index (a no-op in practice, since the old plain unique index made such duplicates impossible).

**Repository** — `SqlAlchemyFindingRepository.add_or_get_by_dedup(finding) -> (Finding, created)`:

- Empty key → plain insert, no conflict target.
- Non-empty key → a **single** `INSERT … ON CONFLICT (project_id, dedup_key) WHERE dedup_key <> '' DO UPDATE SET dedup_key = EXCLUDED.dedup_key RETURNING …`.
  - `DO UPDATE` (self-assignment) rather than `DO NOTHING` so `RETURNING` yields the canonical row without a second round-trip.
  - No other column is touched → an existing finding is never mutated by a duplicate.
  - Only *its own* constraint is absorbed; a foreign-key or other integrity error still propagates (asserted by test).

**Service** — `FindingService.create` returns the canonical finding and does **not** re-project an existing finding into the graph.

> **Live-only bug found and fixed during verification.** The first implementation expressed the conflict predicate as `FindingModel.dedup_key != ""`, which SQLAlchemy renders as a **bind parameter**. PostgreSQL cannot match a bind parameter against an index predicate at plan time, so it raised
> `InvalidColumnReferenceError: there is no unique or exclusion constraint matching the ON CONFLICT specification`
> — intermittently, and only under real concurrent API traffic. Fixed by using the exact literal `text("dedup_key <> ''")`. The in-process integration test did not surface it; only the live 8-way concurrent probe did.

---

## 7. Logout-all revocation design

The JWT/session model was inspected first (`infrastructure/security/jwt.py`, `models/identity.py`, `auth_service.py`). Access tokens are stateless and `get_current_user` already loads the user row on every request (membership is deliberately never trusted from the token).

**Chosen: per-user `token_version`.** Considered and rejected session-backed `jti`, because it needs a per-request `sessions` lookup plus a decision about which session an access token belongs to, while `token_version` expresses "log out all devices" exactly (whole-user revocation, not per-session) and adds **no extra query**.

- Migration `b2c3d4e5f6a8`: `users.token_version INTEGER NOT NULL DEFAULT 0` — additive, server-defaulted, existing rows and pre-existing tokens (no `ver` claim → read as `0`) keep working.
- `create_access_token(..., token_version=)` embeds `ver`.
- `get_current_user` rejects `payload.ver != user.token_version` with `401 "Access token has been revoked."`
- `LogoutAllService` now revokes sessions **and** bumps `token_version` — both are required: bumping alone would let refresh tokens mint fresh access tokens; revoking alone would leave live access tokens working.
- Ordinary validation is untouched (signature, expiry, active-user checks all still run first).

---

## 8. Smaller fixes

1. **`201 Created`** on `POST /ai/prompts` and `POST /ai/context-memory` (both are creation endpoints; every other create route in the codebase already used `201`). Confirmed live.
2. **`ProjectService.require_member` returns 404 for a nonexistent project** before the membership check, so "no such project" is distinguishable from "forbidden". Denial behaviour for **existing** projects is unchanged (still `403 NotAProjectMemberError`).
3. **Removed `get_workflow_suggestion_service` from `deps.py`.** References were confirmed exhaustively (grep across `app/` and `tests/`): the provider, `WorkflowSuggestionService`, and `recommend_workflows` had **no callers** — genuinely unreachable. It constructed three repositories with `session=None`, and `recommend_workflows` immediately calls `finding_repo.list_for_project(...)`, so wiring it would have been an immediate `AttributeError` 500. `application/workflow_suggestion_service.py` is intentionally **kept** (pure application layer, no HTTP surface), with a comment explaining how to wire it correctly if ever needed.

---

## 9. Regression tests

**35 new tests. No existing test was weakened, skipped, or deleted.**

| File | Tests | Coverage |
|---|---|---|
| `tests/api/test_h1_cross_project_authorization.py` | 25 | Cross-project workflow/step/execution/evidence/authorization read **and** mutation, both denial and allowed paths, two users / two projects |
| `tests/integration/test_h1_finding_dedup_concurrency.py` | 6 | Real PostgreSQL: keyless non-collision, canonical duplicate, project scoping, **8 concurrent independent transactions**, 6 concurrent keyless inserts, unrelated-FK-not-swallowed |
| `tests/integration/test_h1_logout_all_revocation.py` | 4 | Real app + real DB: works-before / rejected-after, refresh stays revoked, unrelated user unaffected, two-device same-user kill, re-login, ordinary auth unchanged, `token_version` increments |

Required adversarial cases are all present: Project A member reaching Project B's workflow by id while passing Project A's `project_id`; cross-project step read/update/delete; cross-project execution read; another project's authorization record; evidence download with a valid Project A `finding_id`; evidence metadata disclosure; concurrent duplicate finding creation; access-token reuse after logout-all.

Two existing test doubles were updated because the **injection seam they fake genuinely changed** (`create_access_token` now takes `(user_id, token_version)`): `tests/unit/test_auth_service.py` (5 lambdas) and `tests/api/test_auth_api.py` (2 lambdas). No assertion was changed.

`tests/api/conftest.py` (the pre-existing loop-lifecycle fix) was **kept** — it is still necessary; verified by its absence reintroducing the cross-loop `RuntimeError` in `tests/api`. It is left untouched.

---

## 10. Live attack-probe results

Executed against the running Docker Compose stack (real PostgreSQL, real API on `localhost:9002`) with two users and two projects. **44/44 passed, exit code 0.**

```
P0-A  WORKFLOW CROSS-PROJECT IDOR        17/17 PASS
  [PASS] GET    /workflows/{B}               denied (with ?project_id=A)
  [PASS] GET    /workflows/{B}               denied (with ?project_id=B — victim's own)
  [PASS] PATCH  /workflows/{B}               denied
  [PASS] POST   /workflows/{B}/activate      denied
  [PASS] POST   /workflows/{B}/archive       denied
  [PASS] POST   /workflows/{B}/steps         denied
  [PASS] GET    /workflows/{B}/steps         denied
  [PASS] GET    /workflows/{B}/executions    denied
  [PASS] PATCH  /workflows/steps/{B}         denied
  [PASS] GET    /workflow-executions/{B}     denied
  [PASS] DELETE /workflows/{B}               denied
  [PASS] B's workflow intact after A's attempts
  [PASS] B's step intact after A's attempts
  [PASS] B can still read his own workflow / steps / execution
  [PASS] B's workflow survived A's DELETE

P0-B  EVIDENCE CROSS-PROJECT IDOR        7/7 PASS
  [PASS] GET /evidence/{B}/download ?finding_id=A's   DENIED + no content
  [PASS] GET /evidence/{B}          ?finding_id=A's   DENIED + no content_hash
  [PASS] GET /evidence/{B}/download ?finding_id=B's   DENIED
  [PASS] GET /evidence/{B}   (no finding_id)          DENIED
  [PASS] GET /findings/{B}/evidence                    DENIED
  [PASS] B can download his own evidence (content intact)
  [PASS] B can read his own evidence metadata

P0-C  AUTHORIZATION RECORDS              3/3 PASS
  [PASS] GET  /projects/{B}/authorization denied for A
  [PASS] GET  /projects/{A}/authorization works for A
  [PASS] POST /projects/{B}/authorization denied for A

P1    FINDING DEDUPLICATION              7/7 PASS
  [PASS] three keyless findings all return 201 (no 500)
  [PASS] duplicate dedup_key does not 500
  [PASS] duplicate returns the CANONICAL finding (same id)
  [PASS] duplicate did not overwrite the title
  [PASS] 8 concurrent duplicate POSTs produce no 5xx
  [PASS] 8 concurrent duplicates resolve to ONE finding id
  [PASS] same dedup_key in another project is a NEW finding

P1-B  LOGOUT-ALL REVOCATION              7/7 PASS
  [PASS] A's access token works BEFORE logout-all
  [PASS] logout-all returns 204
  [PASS] A's SAME access token is REJECTED after logout-all
  [PASS] A's refresh token still revoked
  [PASS] unrelated user C's token STILL VALID
  [PASS] unrelated user C's refresh STILL VALID
  [PASS] A can log in again (no permanent lockout)

P2    SMALLER FIXES                      3/3 PASS
  [PASS] POST /ai/prompts returns 201
  [PASS] POST /ai/context-memory returns 201
  [PASS] GET nonexistent project returns 404 (not 403)
```

---

## 11. Full-suite results and failure classification

```
1013 passed, 2 warnings in 132.15s (0:02:12)
```

Baseline 978 passed / 0 failed → 978 + 35 new = **1013**. Zero regressions.

Every failure encountered during the work was classified:

| Failure | Classification | Resolution |
|---|---|---|
| `test_m74_api_smoke` (6), `test_m74_phase3_live` (2), `test_m75_phase1_live` (3) — `httpx.ConnectError` | **Environment artifact, not a defect.** These hardcode `BASE_URL = "http://localhost:9002"`, which is the *host*-published port. They were being run *inside* the `api` container, where 9002 is not bound. | Ran them with a `9002 → 8000` bridge inside the container; all 11 pass. On the host (`make test-backend`) they pass with no bridge. |
| `test_auth_service.py` (4), `test_auth_api.py` (3) — `lambda() takes 1 positional argument but 2 were given` | **Mine.** The injected `create_access_token` seam legitimately gained the `token_version` parameter. | Updated the 7 test doubles; **no assertion weakened**. |
| `test_m75_phase4b3_…::test_f_retry_schedule_survives_restart` | **Pre-existing, order-dependent flake** in the untracked B3 work-in-progress. Passes in isolation; not caused by this hotfix. | Not touched — B3 is out of scope. |
| `RuntimeError: got Future attached to a different loop` | Pre-existing test-harness loop-lifecycle issue, already addressed by `tests/api/conftest.py`. | Kept that fix; extended the same rule to the new integration test module. |

---

## 12. Static-analysis results

| Tool | Baseline | After | Delta |
|---|---|---|---|
| `ruff check .` | 38 errors | **38 errors** | **0** |
| `mypy app` (strict) | 38 errors | **38 errors** | **0** |
| `black --check` (my files) | — | **clean** | — |

The hotfix initially added ruff/mypy errors of its own (2 `E501` + 2 `Cannot infer type of lambda` from an inline lambda, plus 16 in test files). All were fixed: the `deps.py` lambda was replaced with a named `_make_access_token_factory()` factory (which also fixes the mypy inference error), long test lambdas were wrapped, unused imports and a `B007` loop variable were cleaned.

**Black was deliberately not run repo-wide.** `black --check .` reports 147 files needing reformatting — pre-existing formatting debt. Applying it would have produced a large unrelated diff. Instead black was applied only to the 4 files this hotfix created outright; for pre-existing files the black diff was inspected and confirmed to touch only pre-existing lines (`get_by_dedup_key`, `_AI_CAPABLE_PROJECT_ROLES`, `_project_findings_to_graph`), which were left alone.

---

## 13. Migration status

Two migrations, both applied and both round-tripped (`upgrade → downgrade → upgrade`) on the live database.

| Revision | Purpose |
|---|---|
| `a1b2c3d4e5f7` | `idx_findings_dedup` → partial unique `WHERE dedup_key <> ''` |
| `b2c3d4e5f6a8` | `users.token_version INTEGER NOT NULL DEFAULT 0` |

Verified schema:
```
Index "public.idx_findings_dedup"  unique, btree, for table "public.findings",
       predicate (dedup_key <> ''::text)

column_name    | data_type | column_default | is_nullable
token_version  | integer   | 0              | NO
```

Round-trip:
```
upgrade   f3a4b5c6d7e8 -> a1b2c3d4e5f7 -> b2c3d4e5f6a8   OK
downgrade b2c3d4e5f6a8 -> a1b2c3d4e5f7                     OK  (column dropped)
downgrade a1b2c3d4e5f7 -> f3a4b5c6d7e8                     OK  (plain unique index restored)
upgrade   f3a4b5c6d7e8 -> a1b2c3d4e5f7 -> b2c3d4e5f6a8   OK
```

`alembic heads` = `b2c3d4e5f6a8` (single head, no branches). The database was **not** reset.

---

## 14. Files changed

**Modified by this hotfix (17):**

| File | Change |
|---|---|
| `backend/app/api/v1/deps.py` | +4 resource-first deps; `get_current_user` version check; `_make_access_token_factory`; `LogoutAllService` wiring; removed dead provider |
| `backend/app/api/v1/routers/workflows.py` | 12 routes rewired |
| `backend/app/api/v1/routers/evidence.py` | 2 routes rewired |
| `backend/app/api/v1/routers/ai_engine.py` | `201` on 2 create routes (3 lines) |
| `backend/app/api/v1/error_handlers.py` | `WorkflowStepNotFoundError` → 404 |
| `backend/app/application/auth_service.py` | `LogoutAllService` bumps `token_version`; token factory takes `token_version` |
| `backend/app/application/finding_service.py` | `create` uses the dedup upsert |
| `backend/app/application/project_service.py` | `require_member` 404-then-403 |
| `backend/app/domain/entities.py` | `User.token_version` (defaulted) |
| `backend/app/domain/exceptions.py` | `WorkflowStepNotFoundError` |
| `backend/app/domain/repositories.py` | `add_or_get_by_dedup`, `bump_token_version` |
| `backend/app/infrastructure/db/models/identity.py` | `token_version` column |
| `backend/app/infrastructure/db/repositories/finding_repository.py` | `add_or_get_by_dedup` upsert |
| `backend/app/infrastructure/db/repositories/identity_repository.py` | `bump_token_version` |
| `backend/app/infrastructure/security/jwt.py` | `ver` claim |
| `backend/tests/fakes.py` | `add_or_get_by_dedup` fake |
| `backend/tests/unit/test_auth_service.py`, `backend/tests/api/test_auth_api.py` | 7 test doubles updated for the new seam |

**Added (6):** the 2 migrations, `tests/api/test_h1_cross_project_authorization.py`, `tests/integration/test_h1_finding_dedup_concurrency.py`, `tests/integration/test_h1_logout_all_revocation.py` (`tests/api/conftest.py` was already present at baseline).

**Pre-existing and NOT mine (left untouched):** `MILESTONE_3_VERIFICATION_M75_PHASE4B2.md`, `application/workflow_service.py`, `core/config.py`, `infrastructure/celery_app/tasks.py`, `infrastructure/db/models/event_outbox.py`, `infrastructure/db/repositories/event_outbox_repository.py`, `infrastructure/event/relay.py`, `tests/integration/test_m75_phase4b2_*.py`, `tests/integration/test_m75_phase4b3_*.py`, `scripts/doctor.py`, and the `RetryableDeliveryError`/`TerminalDeliveryError` additions in `domain/exceptions.py`.

---

## 15. Remaining risks and limitations

### 15.1 Same defect class still present in 11 AI-engine routes — **must fix**

`GET/POST /ai/context-memory`, `POST /ai/analyzer/correlate`, `POST /ai/planner/plan`, `POST /ai/planner/suggest`, `GET /ai/planner/suggestions`, `POST /ai/planner/suggestions/{action_id}/approve|execute|reject`, `GET /ai/reporter/executive-summary`, `POST /ai/risk-scores`.

Assessment, from reading the handlers:

- **9 are self-consistent and *not* exploitable**: they take a query `project_id` *and scope every query by that same `project_id`* (e.g. `planner.list_for_project(project_id)`). This is the legitimate "project-scoped collection" pattern — the same one the codebase already documents for the autonomous run create/list routes. `execute` additionally passes `expected_project_id=project_id` into the service, which cross-checks.
- **`POST /ai/risk-scores` IS exploitable and is proven.** It takes `body.finding_id` but authorizes only the query `project_id`, and the handler never validates that the finding belongs to that project. Live probe returned a computed risk score (including `ai_rationale`) for another project's finding.

Recommended fix (not applied — out of scope): add a `require_finding_view_permission()`-style resource-first dependency to `POST /ai/risk-scores` so the finding's own project governs access, and ignore the query `project_id`.

### 15.2 Other limitations

- **Single-session logout does not revoke its access token.** Only `logout-all` does, by design. The single-session route revokes one refresh token; a matching access token lives out its TTL. Acceptable per SRS §16.1 ("revoke a single session") but worth a follow-up if immediate revocation of one device is ever required.
- **`token_version` is read on every authenticated request**, so logout-all revocation takes effect immediately with no cache to invalidate. The cost is one integer comparison against a row already loaded.
- **401 vs 403 boundary.** A caller who is authenticated but not a member receives `403`; an id that does not exist receives `404`. This is intentional and more correct, but it does mean an attacker who is a member of *some* project can distinguish "exists" from "not a member" for other projects. This matches the pre-existing platform policy and is unchanged by this hotfix.
- **`ON CONFLICT` predicate is load-bearing.** The literal `text("dedup_key <> ''")` must stay textually identical to the index predicate DDL. Changing one without the other reintroduces `InvalidColumnReferenceError` at runtime. This is called out in a code comment.
- **The `9002 → 8000` bridge is a test-run workaround only.** The 11 live-API tests still hardcode `http://localhost:9002`; making that configurable (e.g. `SPECTER_API_BASE_URL`) would remove the need for the bridge when running pytest inside a container. Not changed here.
- **Docker Desktop restarted mid-session**, which recreated containers from the image and discarded `docker cp`-ed files; the stack had to be rebuilt. Any future verification should `docker compose up -d --build` so `alembic/` and `tests/` come from the host (they are not bind-mounted — only `backend/app` is).

---

## 16. Git status

Nothing was committed, pushed, or tagged, as instructed. Left uncommitted for review.

```
HEAD: 01399d9d006860c67b12534d7e3a78d7cbe7988c   (main)

Modified (pre-existing B3 work — NOT this hotfix):
  MILESTONE_3_VERIFICATION_M75_PHASE4B2.md
  backend/app/application/workflow_service.py
  backend/app/core/config.py
  backend/app/infrastructure/celery_app/tasks.py
  backend/app/infrastructure/db/models/event_outbox.py
  backend/app/infrastructure/db/repositories/event_outbox_repository.py
  backend/app/infrastructure/event/relay.py
  backend/tests/integration/test_m75_phase4b2_outbox_relay_integration.py
  scripts/doctor.py

Modified (this hotfix):
  backend/app/api/v1/deps.py
  backend/app/api/v1/error_handlers.py
  backend/app/api/v1/routers/ai_engine.py
  backend/app/api/v1/routers/evidence.py
  backend/app/api/v1/routers/workflows.py
  backend/app/application/auth_service.py
  backend/app/application/finding_service.py
  backend/app/application/project_service.py
  backend/app/domain/entities.py
  backend/app/domain/exceptions.py        (+ WorkflowStepNotFoundError only)
  backend/app/domain/repositories.py
  backend/app/infrastructure/db/models/identity.py
  backend/app/infrastructure/db/repositories/finding_repository.py
  backend/app/infrastructure/db/repositories/identity_repository.py
  backend/app/infrastructure/security/jwt.py
  backend/tests/api/test_auth_api.py
  backend/tests/fakes.py
  backend/tests/unit/test_auth_service.py

Untracked (this hotfix):
  backend/alembic/versions/a1b2c3d4e5f7_h1_finding_dedup_partial_index.py
  backend/alembic/versions/b2c3d4e5f6a8_h1_user_token_version.py
  backend/tests/api/test_h1_cross_project_authorization.py
  backend/tests/integration/test_h1_finding_dedup_concurrency.py
  backend/tests/integration/test_h1_logout_all_revocation.py

Untracked (pre-existing B3 work — NOT this hotfix):
  backend/tests/api/conftest.py
  backend/tests/integration/test_m75_phase4b3_outbox_relay_integration.py
```

Test data created by the live probes (users, organizations, projects, workflows, steps, executions, findings, evidence, prompt templates, context memory, audit rows) was removed; the pre-existing suite's own residue was left in place. The database was not reset.