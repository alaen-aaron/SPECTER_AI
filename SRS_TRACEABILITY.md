# SPECTER_AI SRS Traceability

**Reviewed:** 2026-12-04
**Specification:** `docs/SPECTER_AI_SRS.md` v1.1  
**Code baseline:** `b9265a6` plus the M11 Phase 2 frontend assessment flow described below

This is a repository-level status audit, not a certification or a claim that every
acceptance criterion has been independently re-tested. A requirement group is
marked **partial** whenever at least one requirement in that group is still open.

## Functional requirement status

| SRS requirements | Status | Repository evidence and remaining work |
|---|---|---|
| FR-1.1–1.6 Authentication and RBAC | Partial | Local auth, hashed passwords, JWT/refresh sessions, organization/project roles and audit exist (`auth_service.py`, `deps.py`). OIDC/SSO is not implemented. |
| FR-2.1–2.4 Organizations and projects | Partial | Multi-tenant organization/project lifecycle and authorization gating exist (`project_service.py`, `scope_guard_service.py`); frontend now selects projects and provides authorization entry and lifecycle activation controls. Confirm client metadata/custom-field coverage and full lifecycle/tagging UX. |
| FR-3.1–3.4 Targets and inventory | Partial | Target types, asset correlation, and execution-time Scope Guard exist (`target_service.py`, `asset_service.py`, `engine.py`); frontend now lists/adds targets and shows scope state. Explicit out-of-scope inventory visibility and all lineage cases need verification. |
| FR-4.1–4.3 Recon | Partial | Recon plugins, workflows, campaign schedules, and deduplication/history services exist. The full passive chain and scheduled asset-diff experience are not demonstrated as one product flow. |
| FR-5.1–5.5 Plugins | Partial | Plugin interface, allow-list validation, per-invocation containers, and target-only egress policy exist. Manifest-based declarations, per-org/project enablement, and community submission validation remain open. |
| FR-6.1–6.5 Orchestration | Partial | DAG workflows, conditions, Celery, cron schedules, campaign schedules, scope revalidation, and concurrency protections exist; frontend can select a plugin/targets, call Scope Guard, and launch scans. Event-triggered execution and scan rate limiting are missing; both workflow condition evaluators fail closed on unknown/missing condition data. |
| FR-7.1–7.6 AI decision engine | Partial | Planner, approval-gated execution, analysis, risk scoring, explanations, and report drafting services exist. Verify score formula against CVSS/exposure requirements; AI-draft watermark and approval UX are not demonstrated in the frontend. |
| FR-8.1–8.3 Attack graph | Partial | Graph projection, path and impact services exist (`graph_projector.py`, `attack_path_service.py`, `impact_analysis_service.py`). Interactive React Flow/BloodHound view and linked evidence/finding interactions remain. |
| FR-9.1–9.3 Evidence | Partial | Evidence records carry collector/time/hash metadata and `EvidenceStore` writes hash-named content-addressed files. Object-store durability, write-once enforcement under concurrent writes, source-scan chain of custody, and screenshot/session capture need end-to-end verification. |
| FR-10.1–10.3 Dashboards | Partial | First frontend workspace shell summarizes project count, recent scans, and unread notifications. SRS executive/technical dashboards, live status feed, risk trends, and historical visualizations remain. |
| FR-11.1–11.3 Reporting | Partial | Versioned reports, finalization, redaction, templates, and PDF export exist (`report_service.py`, `reports.py`). DOCX export and complete acceptance against the SRS report sections remain unverified. |
| FR-12.1–12.3 Collaboration | Partial | M7.5 persists per-user in-app campaign notifications with project-scoped list/read APIs and an idempotent outbox adapter; the new project workspace displays and marks these notifications read. Comments/@mentions, email/Slack/Teams senders, and WebSocket updates remain open. |
| FR-13.1–13.2 Audit and API | Partial | Append-only audit records and REST routes exist. Scoped API keys and complete audit coverage for every listed action are outstanding. |
| FR-14.1–14.6 Knowledge graph | Partial | Project-scoped graph projection, traversal, impact analysis, and graph-aware services exist. Verify all specified node/edge types, automatic projection coverage, and report integration; graph UI remains open under FR-8. |

## Non-functional requirement status

| SRS area | Status | Remaining evidence/work |
|---|---|---|
| Performance and scale | Not verified | No reported p95 benchmark at 50k assets/project or plugin dispatch overhead benchmark. |
| Availability and deployment | Partial | Docker Compose development stack works. HA topology and production deployment configuration are not complete. |
| Security | Partial | Scope Guard, approval boundary, isolated executor, and target-only policy are present. Dependency/image scanning in CI, encryption-at-rest proof, and full security review remain. |
| Auditability | Partial | Audit infrastructure exists; verify before/after completeness for every state-changing operation. |
| Maintainability and coverage | Not verified | Full suite passes at the current baseline, but the SRS >80% domain/service coverage target has not been demonstrated; repository lint/type debt remains. |
| Compliance and retention | Missing / partial | Organization retention policy and user export/delete workflow are not demonstrated. |
| Localization | Missing | English is present; i18n-ready string tables are not demonstrated. |
| Observability | Partial | Structured logs and Prometheus-style metrics exist; distributed traces and production alerting/monitoring are outstanding. |

## M7.5 status reconciliation

`MILESTONE_3_ARCHITECTURE_M75_PHASE0.md` and the header of `PROJECT_PROGRESS.md`
are historical snapshots. Their initial findings that the workflow bypasses
Scope Guard and run-scoped routes trust a query `project_id` were addressed by
later work:

- Workflow steps resolve registered project targets and use
  `ScanService.create` plus the execution engine, which revalidates scope.
- Run-scoped authorization resolves the run and checks membership in its own
  project (`require_project_role_for_run`).
- Schedule claiming uses `FOR UPDATE SKIP LOCKED`; campaign schedules reuse the
  bounded M7.4 autonomous engine.
- The transactional event outbox and retrying relay substrate exist. A new
  adapter now persists deduplicated campaign notifications for current project
  members; webhook/email delivery remains incomplete.
- The executor was updated after the old verification snapshot to use a
  temporary NET_ADMIN-only helper scoped to a plugin network namespace, without
  host PID access.

Verification packages for M7.5 Phases 1–4-B4 provide the historical phase
evidence. They must be read with the later executor validation recorded in the
repository history; Phase 4-B4's failed executor results predate the helper
container fix.

## Development completed during this audit

The persisted workflow evaluator treated an unknown condition operator as
`True`; the template condition evaluator also treated a missing referenced step
as `True`. Those defaults could run a conditional scan despite invalid or
incomplete condition data. Both paths now fail closed. Regression tests cover
the unknown operator and missing reference cases.

## Verification

- Full backend suite (Python 3.12, local PostgreSQL and Redis): **1,040 passed,
  2 warnings** in 135.18 seconds. The warnings are the existing asyncpg
  `Connection._cancel` cleanup RuntimeWarnings in two health tests.
- Focused workflow suites: **79 passed**.
- Ruff and Black checks passed for all changed Python modules and tests.
- `git diff --check` passed.

## UI scope

The React frontend includes session sign-in, authenticated organization/project
selection, authorization record entry, target management, project activation,
scope preflight and scan launch, recent scan status, and project notifications
with mark-as-read. Findings/evidence review, AI recommendations, report
generation/review, SRS dashboards, and graph visualization remain unavailable.
Docker end-to-end validation was not possible in this update because the Docker
Desktop engine was not running; frontend build, lint, formatting, and diff checks
passed.

## Recommended next work

1. Complete the frontend core workflow with findings/evidence inspection and
   report generation/review, then validate the full flow against Docker.
2. Add SRS dashboards, AI approval/review state, and interactive graph views.
3. Extend M7.5 reactions with webhooks; email and WebSocket delivery remain later work.
4. Close enterprise and release gates: API keys/OIDC, retention/export,
   production deployment documentation, CI security checks, coverage, load, and
   performance evidence.

The SRS defines a broad product roadmap, so there is no defensible single
completion percentage until each individual acceptance criterion is assigned
an owner and verified. The current project is beyond the original Milestone 3
scope, but it is not complete against SRS v1.1.
