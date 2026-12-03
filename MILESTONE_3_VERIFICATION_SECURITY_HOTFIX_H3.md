# SPECTER_AI — SECURITY HOTFIX H3

## Risk-Score Read Authorization (`GET /ai/risk-scores/{score_id}`)

**Status:** Complete — implemented, live-verified, left uncommitted for review.
**Base commit:** `01399d9` (`feat(m75): OUTBOX_RELAY_ENABLED-gated outbox relay beat task (Phase 4-B2)`)
**Branch:** `main`
**Date:** 2026-10-10
**Scope note:** Only the read path of `GET /ai/risk-scores/{score_id}` was fixed. No other AI route was touched, M7.5.4-B3/B4 were not resumed, and all pre-existing uncommitted H1, H2 and B3 work was preserved.

---

## 1. Confirmed root cause and affected endpoint

**Endpoint:** `GET /api/v1/ai/risk-scores/{score_id}`

The handler declared **no authorization dependency at all** — only `get_current_user`:

```python
async def get_risk_score(
    score_id: UUID,
    current_user: User = Depends(get_current_user),
    risk_engine: RiskEngineService = Depends(get_risk_engine_service),
) -> RiskScoreResponse:
    score = await risk_engine.get_risk_score(score_id)
```

`current_user` was required but **never used**: it established only *authentication*, never *authorization*. Because a risk score is addressed purely by its UUID, any authenticated user could read any project's score.

**Root cause:** the route is keyed by `{score_id}`, whose path carries no project segment, and no resource-first dependency existed for it — so the ownership chain was never resolved and no membership check ever ran.

**Ownership chain** (verified from the actual model definitions, not assumed):

```
RiskScoreModel.finding_id  ->  NOT NULL, ForeignKey("findings.id", ondelete="CASCADE")
        |
Finding.project_id         ->  the score's authoritative owning project
```

The score carries no `project_id` of its own; its finding is the authoritative owner.

**Impact:** disclosure of `base_score`, `effective_score`, `ai_rationale`, `exposure_modifier`, `review_status` and `source` for any project's findings, given only a score UUID. This was strictly worse than the H2 vulnerability — no project scope had to be supplied at all.

Confirmed live **before** the fix (H2 investigation):

```
A (NOT a member of B's project) reads B's score by id -> 200
  {"id":"692bb4ff-...","finding_id":"361f8734-...","base_score":9.5,
   "effective_score":9.5,"ai_rationale":null,"review_status":"ai_..."}
```

---

## 2. Exact files changed and why

| File | Change | Why |
|---|---|---|
| `backend/app/api/v1/deps.py` | Added `require_risk_score_view_permission()` (+ import of `FindingNotFoundError`) | The route is keyed by `{score_id}` with no project segment, so `require_project_role` cannot bind and no existing helper resolves a score's owner. Adding a dependency factory here is the codebase's established location for resource-first checks (`require_evidence_view_permission`, `require_project_role_for_workflow`, …). **Additive only** — `require_project_role` and every other helper were left untouched. |
| `backend/app/api/v1/routers/ai_engine.py` | `get_risk_score` gains one `Depends(require_risk_score_view_permission())` (+ its import and `ProjectMember` import) | Wire the new check into the route. The handler body, signature semantics and response construction are unchanged. |
| `backend/tests/api/test_h3_risk_score_read_authorization.py` | **new** — 11 regression tests | Cover the defect and its boundaries. |

Nothing else was touched. In particular: **no API schema change**, **no new migration**, **no environment/dependency change**, **no compose/Makefile change**, and **no B3 file modified**.

### Justification for touching `deps.py`

The brief said not to change `deps.py` "unless inspection proves a change is strictly necessary". Inspection confirmed it is strictly necessary:

* `require_project_role` binds `project_id` from the **path** — this path has no project segment, and a caller-supplied project must never be trusted.
* `require_finding_view_permission` binds `finding_id` from the path — this route's path param is `score_id`.
* `require_evidence_view_permission` binds `evidence_id` — same mismatch.

No existing helper resolves `score_id → finding → project`, so a new one is required. The change is purely additive; a shared-dependency refactor was **not** needed.

---

## 3. Authorization strategy and error behavior

### Strategy — resource-first, mirroring `require_evidence_view_permission`

```
score_id (path)
   -> RiskScore                (RiskEngineService.get_risk_score)
   -> score.finding_id         (NOT NULL FK -> findings.id)
   -> Finding                  (finding repository)
   -> finding.project_id       (authoritative owner)
   -> ProjectService.require_member(finding.project_id, current_user.id)
```

```python
def require_risk_score_view_permission() -> Callable[..., Awaitable[ProjectMember]]:
    async def _checker(
        score_id: UUID,
        current_user: User = Depends(get_current_user),
        risk_engine: RiskEngineService = Depends(get_risk_engine_service),
        finding_repo: SqlAlchemyFindingRepository = Depends(get_finding_repository),
        project_service: ProjectService = Depends(get_project_service),
    ) -> ProjectMember:
        score = await risk_engine.get_risk_score(score_id)
        finding = await finding_repo.get(score.finding_id)
        if finding is None:
            raise FindingNotFoundError(score.finding_id)
        return await project_service.require_member(finding.project_id, current_user.id)

    return _checker
```

### Design decisions

* **The score is loaded through `RiskEngineService.get_risk_score`** — the same call the handler already makes. A missing score therefore keeps its *existing* `RiskScoreNotFoundError` → `404 risk-score-not-found` behaviour instead of introducing a parallel not-found path. No duplicated ownership logic was added.
* **`get_finding_repository` rather than `get_finding_service`** — the latter constructs an `AssetRepository` and a `GraphService` that this check never touches. The lighter provider matches how `require_report_version_view_permission` reaches a repository directly.
* **Query cost: three queries, each necessary** — score (PK), finding (PK, via the FK), membership. No joins and no N+1. The handler re-reads the score by PK, exactly as the H1 evidence route does when its dependency and handler both load the resource; this is one redundant indexed lookup, chosen over deviating from the convention that every permission dependency returns a membership entity.
* **Orphaned score fails closed.** `findings` is deleted with `CASCADE`, so a score whose finding is missing should be unreachable. The defensive branch raises `FindingNotFoundError` (404) rather than falling through to a membership check against an unknown project.

### Error behavior

| Condition | Error | Status / type |
|---|---|---|
| No / invalid bearer token | `HTTPException` from `get_current_user` | `401` |
| Score does not exist | `RiskScoreNotFoundError` | `404 risk-score-not-found` (unchanged) |
| Score exists, finding missing | `FindingNotFoundError` | `404 finding-not-found` |
| Caller not a member of the owning project | `NotAProjectMemberError` | `403 not-a-project-member` |
| Malformed `score_id` | FastAPI validation | `422` |

No new error type, no new status code, and no arbitrary status was introduced. Unauthorized responses return only the RFC 7807 problem body — no score fields, and no ownership detail beyond the project UUID the caller would have to already know to reach the check.

**Preserved for authorized members:** the `RiskScoreResponse` schema, every field, and the handler body are untouched.

---

## 4. Regression tests and actual results

**11 new tests** in `backend/tests/api/test_h3_risk_score_read_authorization.py`. No existing test was weakened, altered or removed.

Fixture: two users, two organizations, two projects, a finding and a **real score** in each (produced through `RiskEngineService.compute_risk_score`, so the H2 `expected_project_id` guard is exercised on the way in). A third user **Rita** belongs to *both* projects so membership alone cannot stop her. A stub `LLMProvider` produces a real, checkable `ai_rationale` — a leak assertion against `None` would prove nothing.

| # | Test | Result |
|---|---|---|
| 1 | `test_member_can_read_own_projects_score` — authorized read, full response-shape assertions (`id`, `finding_id`, `base_score` 7.5, `exposure_modifier`, `effective_score`, `review_status`, `source`, `computed_at`) | PASS |
| 2 | `test_owner_of_project_b_can_read_bobs_score_with_rationale` — proves the authorized payload really contains `ai_rationale` | PASS |
| 3 | `test_member_of_both_projects_may_read_both_scores` — membership in the owning project is the criterion | PASS |
| 4 | **`test_project_a_member_cannot_read_project_b_score_by_uuid`** — the exploit | PASS |
| 5 | `test_user_with_no_membership_in_owning_project_is_denied` | PASS |
| 6 | `test_query_project_param_cannot_override_ownership` — `?project_id=A` cannot unlock B's score | PASS |
| 7 | `test_malformed_score_id_is_rejected` — 422 | PASS |
| 8 | **`test_unauthenticated_caller_is_rejected`** — 401 | PASS |
| 9 | `test_bogus_bearer_token_is_rejected` — 401 | PASS |
| 10 | **`test_nonexistent_score_returns_404`** — `404 risk-score-not-found` | PASS |
| 11 | `test_score_whose_finding_is_missing_returns_404` — defensive orphan branch fails closed | PASS |

Every denial additionally asserts the response contains none of `base_score`, `effective_score`, `ai_rationale`, `exposure_modifier`, nor the secret finding title or rationale.

**Focused results:**
```
tests/api/test_h3_risk_score_read_authorization.py ...........   11 passed
H3 + H2 + risk-engine unit .......................              35 passed
```

**Isolation/cleanup:** all test data is in-memory (`tests/fakes.py`) inside a function-scoped fixture — nothing is written to the database, so cleanup is automatic and reliable.

---

## 5. Live HTTP probes

Real HTTP against the running Docker Compose stack (real PostgreSQL, API on `localhost:9002`), two users and two projects. **21/21 passed, exit code 0.**

| Probe | Status | Observed |
|---|---|---|
| B (owner) reads B's score | **200** | `base_score=9.5`, `effective_score=9.5`, correct `finding_id` |
| Response schema unchanged | **200** | all 9 expected keys present |
| A reads A's score | **200** | authorized same-project read unaffected |
| A (non-member of B) reads B's score | **403** | `type = .../not-a-project-member`, **no score data leaked** |
| **A reads B's score by UUID (the exploit)** | **403** | not 2xx, **no score data leaked** |
| A passes `?project_id=A` to override ownership | **403** | **no score data leaked** |
| User with no project membership at all | **403** | **no score data leaked** |
| Unauthenticated, no token | **401** | **no score data leaked** |
| Unauthenticated, bogus bearer | **401** | **no score data leaked** |
| Nonexistent score (authenticated) | **404** | `type = .../risk-score-not-found` |
| Malformed score id | **422** | FastAPI validation |

Leak markers checked on every rejected response: `base_score`, `effective_score`, `ai_rationale`, `exposure_modifier`, and the secret finding title.

---

## 6. Full-suite, Ruff, mypy and formatting results

**Full suite** — run twice, both green:
```
1037 passed, 2 warnings in 123.63s (0:02:03)
1037 passed, 2 warnings in 121.88s (0:02:01)
```
H2 baseline 1026 + 11 H3 tests = **1037**. Zero regressions.

| Tool | H2 baseline | After H3 | Delta |
|---|---|---|---|
| `ruff check .` | 38 errors | **38 errors** | **0** |
| `mypy app` (strict) | 38 errors | **38 errors** | **0** |
| `black --check` (H3 files) | — | **clean** | — |

H3 initially introduced one ruff error (`F401` unused `LLMMessage` import in the new test file); it was fixed, and black was applied to that file. `deps.py` is black-clean. `ai_engine.py` was deliberately **not** reformatted: `black --diff` confirms its complaints are on pre-existing lines (`_AI_CAPABLE_PROJECT_ROLES`) unrelated to H3.

No migrations were needed; `alembic heads` remains `b2c3d4e5f6a8`.

---

## 7. Failures and limitations

### B3 outbox flake — observed result and evidence

Per the brief, the B3 implementation and tests were **not** modified, and **shared outbox data was not deleted** during H3.

* **Observed in H3:** the flake did **not** manifest. Both full-suite runs passed 1037/1037.
* **Residue was present during those runs.** `event_outbox` held 3 committed rows — 1 `delivered` plus 2 `pending` and therefore claimable:

  ```
  event_id                | status    | available_after        | attempts
  ab427064-99e9-48ae-…    | delivered | 2026-10-10 15:57:10    |        2
  cbe210e2-322a-4892-…    | pending   | 2026-10-10 15:57:36    |        0
  8c5966f7-52f1-41b9-…    | pending   | 2026-10-10 15:57:36    |        0
  ```

  This is the exact residue shape that produced the failure during the H2 investigation.
* **Running the outbox tests directly with that residue present: `24 passed`.** Row count dropped 3 → 1, i.e. those files clean up after themselves; the residue that persists is left by *other* modules in a full-suite run.
* **Conclusion:** manifestation depends on execution ordering relative to whichever outbox tests commit rows — not simply on residue existing. The root cause documented in H2 stands: those tests assert strict equality on a **global** `claim_next_batch` over a shared, non-isolated table (`assert [e.id for e in claimed] == [due]`).
* **Not caused by H3:** H3 modified no outbox code or tests and wrote no database rows.

Reproducibility record from the H2 investigation (for reference, not re-run in H3): passes 3/3 in isolation, 2/2 in `tests/integration` alone, fails intermittently in full-suite runs, and two consecutive full-suite runs passed 1026/1026 after residue removal.

### Other limitations

1. **No role gate on the read path.** `require_risk_score_view_permission` enforces *membership* only, matching `require_evidence_view_permission` and `GET /findings/{finding_id}`. A `read_only` or `client_viewer` member can therefore read risk scores for their project. This is consistent with the platform's existing read semantics; if the SRS intends risk scores to be tester-only, that is a policy decision, not a security gap, and was not changed unilaterally.

2. **Redundant score read.** The dependency loads the score and the handler re-reads it by PK (one extra indexed lookup). Chosen for convention consistency with the H1 evidence route; avoidable only by having the dependency return the score, which would break the "permission dependency returns a membership entity" pattern used by ~10 helpers.

3. **UUID unguessability no longer matters here** — the check no longer depends on the caller being unable to guess the id. It still matters for any not-yet-audited resource-id route.

4. **Other AI read routes remain unaudited.** H1/H2/H3 fixed `/ai/risk-scores` (write and read). No claim is made about `GET /ai/planner/suggestions/{action_id}`, `/ai/risk-scores`-adjacent endpoints, or the prompt-template routes. A dedicated AI-router read-path audit would be worthwhile.

5. **`GET /ai/planner/suggestions/{action_id}`** relies on service-enforced `expected_project_id`-style guards rather than a dependency. If a future route forgets to pass that argument the check would silently lapse; a dependency-level guard would be more robust.

---

## 8. Confirmation that H1, H2 and B3 work was preserved

Compared against a `git diff` / `git status` / `git diff --numstat` snapshot taken **before** H3 began. Exactly three files changed:

```
CHANGED: backend/app/api/v1/deps.py                          171/19 -> 218/19
CHANGED: backend/app/api/v1/routers/ai_engine.py               13/2  ->  20/3
ADDED:   backend/tests/api/test_h3_risk_score_read_authorization.py
```

Verification details:

* **H1 and H2 preserved.** `require_risk_score_view_permission` is purely additive to `deps.py`; `require_project_role` and all H1 helpers are unchanged. In `ai_engine.py` the H2 `expected_project_id` guard and H1's two `201` responses are intact in the diff. Both H1/H2 migrations and all H1/H2 test files are untouched.
* **B3 preserved.** `relay.py`, `event_outbox_repository.py`, `event_outbox.py`, `tasks.py`, `core/config.py`, `test_m75_phase4b2_*.py`, `test_m75_phase4b3_*.py` and `scripts/doctor.py` show identical status and identical line counts to the pre-H3 snapshot. No B3 test or implementation was modified.
* **H1/H2 verification reports untouched** — both remain untracked and unmodified.
* **No accidental changes** to API schemas, migrations, environment configuration, dependencies, `infra/docker-compose.yml`, `Makefile` or Dockerfiles.
* **No `git reset` / `checkout --` / `restore` / `stash`** was run. Nothing was staged, committed, pushed or tagged; `git add .` was never used.
* **Test data cleaned without resetting the database.** H3 probe users, organizations and audit rows removed (`h3_users=0`, `h3_orgs=0`). Shared `event_outbox` rows were deliberately left untouched as instructed.

---

## 9. Final Git status

```
HEAD: 01399d9d006860c67b12534d7e3a78d7cbe7988c   (main)
```

**Changed by H3:**

```
 M backend/app/api/v1/deps.py                                  (additive: +1 import, +1 helper)
 M backend/app/api/v1/routers/ai_engine.py                      (additive: GET /risk-scores/{id} only)
?? backend/tests/api/test_h3_risk_score_read_authorization.py
?? MILESTONE_3_VERIFICATION_SECURITY_HOTFIX_H3.md
```

**Unchanged by H3** — all 29 other modified and 8 untracked entries from the pre-H3 snapshot, comprising all H1 work, all H2 work, and all pre-existing B3 work.

Stack: all 8 services healthy; `/api/v1/health` → 200; `alembic current` → `b2c3d4e5f6a8 (head)`.