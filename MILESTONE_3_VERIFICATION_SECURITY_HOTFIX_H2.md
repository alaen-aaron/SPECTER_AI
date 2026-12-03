# SPECTER_AI — SECURITY HOTFIX H2

## AI Risk-Score Cross-Project Authorization

**Status:** Complete — implemented, live-verified, left uncommitted for review.
**Base commit:** `01399d9` (`feat(m75): OUTBOX_RELAY_ENABLED-gated outbox relay beat task (Phase 4-B2)`)
**Branch:** `main`
**Date:** 2026-10-10
**Scope note:** Only `POST /ai/risk-scores` was fixed. M7.5.4-B3/B4 were **not** started. All pre-existing uncommitted H1 and B3 work was preserved untouched.

---

## 1. Vulnerability and root cause

`POST /api/v1/ai/risk-scores` addresses a finding by `body.finding_id`, and its path (`/ai/risk-scores`) carries **no project segment**. It authorized with:

```python
_member: object = Depends(require_project_role(*_AI_CAPABLE_PROJECT_ROLES))
```

`require_project_role` declares a `project_id` parameter. FastAPI binds such a parameter from the **path** when the path contains `{project_id}`, and otherwise resolves it as a **query** parameter. On this route it therefore came from the caller's query string — so the caller chose which project the membership/role check ran against, while the handler scored a finding chosen by `id`:

```
caller --(?project_id=<a project they belong to>)--> membership check PASSES
       --(body.finding_id = <any finding id>)----> handler scores it and returns
                                                   base_score, effective_score,
                                                   and ai_rationale
```

**Root cause:** authorization was performed against a *caller-supplied scope* instead of against the *resource that was actually loaded*. The service already loaded the finding (`RiskEngineService.compute_risk_score` → `self._finding_repo.get(finding_id)`) but discarded its `project_id` — nothing ever compared it to the claimed scope.

**Impact:** any user who was a member of *any* project with an AI-capable role (owner / admin / lead_tester / tester) could obtain the risk score **and AI-generated rationale** for any finding in any project, given only the finding UUID. Project confidentiality (SRS §16.2) was bypassed; this is a cross-project information disclosure.

Confirmed live *before* the fix (H1 probe, `RUN_TAG=0a49f87e80`):

```
A → POST /api/v1/ai/risk-scores?project_id=<A>  {"finding_id": "<B's finding>"}
  → 200  {"finding_id":"909f6b7a-...","base_score":9.5,"effective_score":9.5,...}
```

---

## 2. Authorization flow before and after

### Before

```
POST /ai/risk-scores?project_id=<CALLER-CONTROLLED>
        │
        ├─ require_project_role(project_id=<CALLER-CONTROLLED>)
        │      └─ require_member(caller, <CALLER-CONTROLLED>)   ← the only check
        │
        └─ RiskEngineService.compute_risk_score(body.finding_id)
               └─ finding = finding_repo.get(body.finding_id)
               └─ finding.project_id   ← loaded, then IGNORED
               └─ return score + ai_rationale
```

### After

```
POST /ai/risk-scores?project_id=<claimed scope>
        │
        ├─ require_project_role(project_id=<claimed scope>)
        │      └─ membership + role gate on the claimed scope   (unchanged)
        │
        └─ RiskEngineService.compute_risk_score(
                   body.finding_id,
                   expected_project_id=project_id,      ← NEW
               )
               ├─ finding = finding_repo.get(body.finding_id)   → 404 if absent
               ├─ if finding.project_id != expected_project_id:
               │        raise FindingProjectMismatchError      → 403   ← NEW
               └─ ... scoring unchanged ...
```

The **authoritative resource wins**: the comparison uses `finding.project_id` read from storage, never anything the caller supplied. The guard runs *before* any scoring work, so a mismatched request neither computes a score nor persists a row.

---

## 3. Implementation details

### 3.1 A rejected first approach (worth recording)

The first implementation followed H1's pattern exactly: a new `require_finding_ai_permission()` dependency in `deps.py` that read the finding id with `Body(..., embed=True)`.

**This was rejected because it silently broke the HTTP contract.** When a dependency declares an embedded `Body`, FastAPI treats the route as having more than one body field and switches the expected wire format to `{"body": {...}, "finding_id": ...}`. Every existing client sending the documented flat body would have received:

```
422 {"detail":[{"type":"missing","loc":["body","body"],"msg":"Field required"}]}
```

The in-process API test caught it immediately (`6 failed`). Nothing was shipped on this approach.

### 3.2 Adopted approach

The resource is already loaded by the service, and the repository already contains the in-repo idiom for exactly this situation — `PlannerService.execute_approved(expected_project_id=...)`, used by `POST /ai/planner/suggestions/{action_id}/execute`. H2 reuses that idiom:

**`backend/app/application/risk_engine_service.py`**

```python
async def compute_risk_score(
    self,
    finding_id: UUID,
    exposure_modifier: float = 0.0,
    expected_project_id: UUID | None = None,
) -> RiskScore:
    ...
    finding = await self._finding_repo.get(finding_id)
    if finding is None:
        raise FindingNotFoundError(finding_id)

    # Authoritative resource wins: the finding's own project_id, not the
    # caller's claim. Checked before any scoring work so a mismatched
    # request neither computes nor persists anything.
    if expected_project_id is not None and finding.project_id != expected_project_id:
        raise FindingProjectMismatchError(finding_id, expected_project_id, finding.project_id)
```

**`backend/app/api/v1/routers/ai_engine.py`** — the route declares `project_id` explicitly and forwards it. `require_project_role(*_AI_CAPABLE_PROJECT_ROLES)` is **unchanged**, so the membership and role gates are untouched:

```python
async def compute_risk_score(
    body: RiskScoreCreate,
    project_id: UUID,
    current_user: User = Depends(get_current_user),
    _member: object = Depends(require_project_role(*_AI_CAPABLE_PROJECT_ROLES)),
    risk_engine: RiskEngineService = Depends(get_risk_engine_service),
) -> RiskScoreResponse:
    score = await risk_engine.compute_risk_score(
        body.finding_id,
        exposure_modifier=body.exposure_modifier,
        expected_project_id=project_id,
    )
```

**`backend/app/domain/exceptions.py`** — new `FindingProjectMismatchError`, following the existing `DomainError` pattern (attributes + message).

**`backend/app/api/v1/error_handlers.py`** — mapped to `(403, "finding-project-mismatch")`, consistent with the existing `InsufficientPermissionError`/`NotAProjectMemberError` permission family. No arbitrary status codes were introduced.

### 3.3 Design decisions

- **Guard placed in the service, not the router** — the finding is loaded there, so this keeps router logic to wiring and satisfies "avoid a broad refactor of the AI router".
- **No new dependency in `deps.py`** — H1's `deps.py` was left byte-identical.
- **`?project_id=` stays required** (pre-existing contract, unchanged). The claimed scope is what gets verified, so making it optional would weaken the check rather than strengthen it.
- **Guard runs before scoring** — a rejected request produces no `risk_scores` row, closing the write-side of the leak.
- **Error taxonomy**: *nonexistent finding* → `404 finding-not-found`; *wrong project scope* → `403 finding-project-mismatch`; *not a member of the owning project* → `403 not-a-project-member`. Both facts used for the mismatch decision are supplied by the caller, so no resource existence is hidden or revealed by it.
- **Other AI endpoints untouched.** Source inspection confirmed the remaining AI routes are self-consistent (each scopes its own queries by the same `project_id` it authorizes), so no shared-dependency change was required.
- **`RiskEngineService.compute_risk_score` gained a keyword-only-with-default parameter**, so all existing call sites and the existing 25 service/unit tests keep working unchanged.

---

## 4. Regression tests

**13 new tests** in `backend/tests/api/test_h2_risk_score_authorization.py`. No existing test was weakened, skipped, or deleted.

Fixture: two users, two organizations, two projects, one finding in each. A third user (**Rita**) is a `tester` in **both** projects — so membership alone can never stop her, and only the resource-first guard can. Tests drive the real ASGI app with in-memory fakes.

| # | Test | Proves |
|---|---|---|
| 1 | `test_project_a_member_can_score_own_project_finding` | Legitimate same-project scoring still works; `HIGH → 7.5` |
| 2 | `test_project_id_scope_remains_required` | Contract preserved; omitting scope → `422` |
| 3 | `test_exposure_modifier_still_applied` | `7.5 + 1.5 = 9.0` |
| 4 | `test_critical_severity_score_unchanged` | `CRITICAL → 9.5` |
| 5 | **`test_cannot_score_other_projects_finding_with_own_project_id`** | **The exploit: A + A's project + B's finding → `403 finding-project-mismatch`, and no `base_score` / `effective_score` / `ai_rationale` / title in the body** |
| 6 | `test_no_risk_score_persisted_for_denied_request` | Write-side leak closed |
| 7 | **`test_mismatch_rejected_even_for_member_of_both_projects`** | Rita (member of both) is still rejected for A-scope + B-finding, **and** may legitimately score B's finding under B's scope |
| 8 | `test_victim_project_id_also_denied` | Naming the victim's project does not help |
| 9 | `test_omitting_project_scope_cannot_bypass_the_check` | No scope-less path reaches scoring |
| 10 | `test_nonexistent_finding_returns_404` | `404 finding-not-found` |
| 11 | `test_caller_lacking_permission_on_owning_project_is_denied` | Caller not a member of the owning project → `403 not-a-project-member`, nothing disclosed |
| 12 | `test_read_only_member_cannot_score` | Role gate preserved (`_AI_CAPABLE_PROJECT_ROLES`) |
| 13 | `test_duplicate_score_for_same_finding_still_conflicts` | `RiskScoreAlreadyExistsError` behaviour unchanged |

Focused run: **13 passed**. Existing risk-engine tests (`test_risk_engine_service.py`, `test_acceptance_bugfixes.py`) still pass unmodified.

---

## 5. Live attack-probe results

Against the running Docker Compose stack (real PostgreSQL, real API on `localhost:9002`). **18/18 passed, exit code 0.**

```
ATTACK — A names A's project but submits B's finding
  [PASS] exploit DENIED (not 2xx)
  [PASS] status is 403
  [PASS] error type is finding-project-mismatch
  [PASS] NO score/rationale/title disclosed

  variant: A names the VICTIM's project for B's finding
  [PASS] DENIED on membership of owning project
  [PASS] NO disclosure

  variant: A omits project_id entirely
  [PASS] DENIED (scope is required)
  [PASS] NO disclosure

  variant: nonexistent finding id
  [PASS] nonexistent finding -> 404
  [PASS] 404 type is finding-not-found

LEGITIMATE — same-project scoring must still work
  [PASS] A scores A's own finding -> 200
  [PASS] score is for A's finding
  [PASS] algorithm unchanged: HIGH -> base_score 7.5
  [PASS] effective_score equals base with no modifier
  [PASS] exposure_modifier still applied
  [PASS] B scores B's own finding -> 200
  [PASS] algorithm unchanged: CRITICAL -> base_score 9.5
  [PASS] duplicate score still conflicts -> 409
```

Leak markers checked in every denied response: `base_score`, `effective_score`, `ai_rationale`, and the secret finding title.

---

## 6. Full-suite results

```
1026 passed, 2 warnings in 118.68s (0:01:58)
```

H1 baseline 1013 + 13 H2 tests = **1026**. Zero regressions. Verified stable across consecutive runs.

### Pre-existing flaky tests — independently investigated, not merely asserted

The brief required that pre-existing failures not be claimed without comparison or independent reproduction. Both flaky outbox tests were reproduced and root-caused:

**Observed behaviour:** during full-suite runs different outbox tests failed intermittently —
`test_m75_phase4b1_...::test_c_claim_excludes_future_available_after` (once), and
`test_m75_phase4b3_...::test_f_retry_schedule_survives_restart` (during H1, before H2 existed).

**Reproduction evidence:**
- Both pass **3/3 in isolation**.
- Both pass **2/2 when `tests/integration` runs alone (122 passed)**.
- They fail **only intermittently in full-suite runs**.
- The B3 flake was already observed **during H1 verification, before any H2 change existed** — independent reproduction.

**Root cause:** the tests assert on a **global** claim query against a shared, non-isolated `event_outbox` table using strict equality:

```python
claimed = await repo.claim_next_batch(now, limit=10)
assert [e.id for e in claimed] == [due]      # global scope
```

The `db_session` fixture rolls back only its own transaction; outbox tests that commit through their own session leave rows behind. Confirmed in the database:

```
event_id                |  status   |  available_after        | attempts
868e5d32-6343-4b21-...  | delivered | 2026-10-10 15:26:42    |        2
dceef96b-c813-47d9-...  | pending   | 2026-10-10 15:27:06    |        0
098e7490-83de-4ec9-...  | pending   | 2026-10-10 15:27:06    |        0
```

The two `pending` rows are claimable, so `claim_next_batch` returns them alongside the test's own row and the strict-equality assertion fails.

**Proof it is residue-driven and not H2:** after deleting the 3 residual rows, **two consecutive full-suite runs passed 1026/1026**. The residue regenerates on every suite run, which is why the failures recur intermittently.

**Conclusion:** a latent test-isolation defect in the pre-existing B1/B3 outbox tests. H2 changed no outbox code, and H2's own tests are pure in-memory fakes that write no rows. Fixing it belongs to the B3 work in progress and is deliberately **not** done here.

---

## 7. Static-analysis results

| Tool | H1 baseline | After H2 | Delta |
|---|---|---|---|
| `ruff check .` | 38 errors | **38 errors** | **0** |
| `mypy app` (strict) | 38 errors | **38 errors** | **0** |
| `black --check` (H2 files) | — | **clean** | — |

Black was applied only to the two files H2 owns (`risk_engine_service.py`, the new test). `ai_engine.py` was left alone because `black --diff` confirms its complaints are on pre-existing lines (`_AI_CAPABLE_PROJECT_ROLES`), which reformatting would turn into unrelated churn. The one black complaint in `risk_engine_service.py` was on a line H2 introduced, and applying black changed only that line.

No new migrations: H2 required no schema change. `alembic heads` remains `b2c3d4e5f6a8`.

---

## 8. Files changed specifically for H2

| File | Change |
|---|---|
| `backend/app/application/risk_engine_service.py` | `compute_risk_score` gains `expected_project_id` and the authoritative mismatch guard; imports `FindingNotFoundError`/`FindingProjectMismatchError` at module scope |
| `backend/app/api/v1/routers/ai_engine.py` | `compute_risk_score` declares `project_id` and forwards it as `expected_project_id` (route only — H1's two `201` changes untouched) |
| `backend/app/domain/exceptions.py` | `FindingProjectMismatchError` (additive only) |
| `backend/app/api/v1/error_handlers.py` | import + `(403, "finding-project-mismatch")` mapping (additive only) |
| `backend/tests/api/test_h2_risk_score_authorization.py` | **new** — 13 regression tests |

Verified by comparing `git status --porcelain` and per-file diffs against a snapshot taken before H2 began: **exactly these 5 files**, and within the 3 files H1 had already modified, the only H2 additions are the ones listed above. `backend/app/api/v1/deps.py` is byte-identical to its H1 state.

---

## 9. Preserved pre-existing modifications

Untouched by H2 (unchanged from the snapshot taken at H2 start):

**H1 work:** `api/v1/deps.py`, `api/v1/routers/workflows.py`, `api/v1/routers/evidence.py`, `application/auth_service.py`, `application/finding_service.py`, `application/project_service.py`, `domain/entities.py`, `domain/repositories.py`, `infrastructure/db/models/identity.py`, `infrastructure/db/repositories/finding_repository.py`, `infrastructure/db/repositories/identity_repository.py`, `infrastructure/security/jwt.py`, `tests/api/conftest.py`, `tests/fakes.py`, `tests/unit/test_auth_service.py`, `tests/api/test_auth_api.py`, the two H1 migrations, the three H1 test files, and `MILESTONE_3_VERIFICATION_SECURITY_HOTFIX_H1.md`.

**Pre-existing B3 work:** `infrastructure/event/relay.py`, `infrastructure/db/repositories/event_outbox_repository.py`, `infrastructure/db/models/event_outbox.py`, `infrastructure/celery_app/tasks.py`, `core/config.py`, `application/workflow_service.py`, `tests/integration/test_m75_phase4b2_*.py`, `tests/integration/test_m75_phase4b3_*.py`, `scripts/doctor.py`, `MILESTONE_3_VERIFICATION_M75_PHASE4B2.md`, and `RetryableDeliveryError`/`TerminalDeliveryError` in `domain/exceptions.py`.

No `git reset`, `git checkout --`, `git restore`, staging, commit, push, or tag was performed.

---

## 10. Remaining risks

1. **`?project_id=` remains the caller's claim.** It is now *verified* rather than *trusted*, which closes the disclosure, but the model is still "declare a scope, then be checked against it". A future refactor to true resource-first routing (e.g. `/ai/risk-scores` keyed by finding id in the path) would remove the need for the consistency assertion entirely. Not attempted here — it would change the public API surface.

2. **`GET /ai/risk-scores/{score_id}` has no authorization at all — CONFIRMED VULNERABLE, not fixed.** The route calls `risk_engine.get_risk_score(score_id)` with **no** membership dependency at all; `current_user` is used only to require *some* authenticated user. Verified live against the running stack (A is not a member of B's project, and reads B's score by UUID alone):

```
B scores its own finding -> 200; score_id=692bb4ff-...
A (NOT a member of B's project) reads B's score by id -> 200
  {"id":"692bb4ff-...","finding_id":"361f8734-...","base_score":9.5,
   "effective_score":9.5,"ai_rationale":null,"review_status":"ai_..."}
  leaked markers: ['base_score', 'ai_rationale', '361f8734-...']
```

This is **strictly worse** than the H2 vulnerability: no project scope is required at all — only a score UUID — and it exposes the same `base_score`/`effective_score`/`ai_rationale` payload. It was scoped out ("Fix ONLY the `/ai/risk-scores` resource-authorization vulnerability") and deliberately **not** touched. **Recommended as the immediate next security item.** The fix is the same resource-first shape: load the score → its finding → the owning project → authorize.

3. **UUID unguessability is doing work.** All resource ids are random UUID4. H2 removes reliance on that for score *computation*, but finding 2 above still depends entirely on it.

4. **Other AI routes re-checked, not re-fixed.** The 9 remaining project-scoped AI endpoints were verified by source inspection to scope their own queries by the same `project_id` they authorize, so they are self-consistent. That was an analysis, not a live exploit attempt for each; a dedicated AI-router audit would be worthwhile.

5. **Pre-existing outbox test-isolation defect remains** (§6). It will keep causing intermittent full-suite failures until the B1/B3 tests scope their claim assertions to their own rows. Out of scope here.

6. **`GET /ai/planner/suggestions/{action_id}` etc.** rely on `expected_project_id`-style guards inside the service for some verbs; these were inspected in H1 and found sound, but they are service-enforced rather than dependency-enforced, so a future route that forgets to pass the parameter would silently lose the check.

---

## 11. Final Git status

Nothing committed, pushed, or tagged. Left uncommitted for review.

```
HEAD: 01399d9d006860c67b12534d7e3a78d7cbe7988c   (main)
```

**Changed by H2:**

```
 M backend/app/api/v1/error_handlers.py                        (H2 addition on top of H1)
 M backend/app/api/v1/routers/ai_engine.py                      (H2 addition on top of H1)
 M backend/app/application/risk_engine_service.py
 M backend/app/domain/exceptions.py                             (H2 addition on top of H1 + B3)
?? backend/tests/api/test_h2_risk_score_authorization.py
```

**Unchanged by H2** — every other modified/untracked file from the H2-start snapshot, including all H1 work and all pre-existing B3 work (full list in §9). `MILESTONE_3_VERIFICATION_SECURITY_HOTFIX_H1.md` is unmodified.

**Test data cleanup:** H2 probe users, organizations, projects, findings and audit rows removed; residual `event_outbox` rows removed. Verified `h2_users=0`, `h2_orgs=0`, `outbox=0`. The database was **not** reset.

**Stack:** all 8 services healthy; API `/api/v1/health` → 200; `alembic current` → `b2c3d4e5f6a8 (head)`.