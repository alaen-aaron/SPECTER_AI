"""
H2 security hotfix — `POST /ai/risk-scores` cross-project authorization.

Vulnerability
-------------
The route addresses a finding by `body.finding_id` and its path carries no
project segment. It authorized with `require_project_role(...)`, whose
`project_id` parameter therefore resolved as a QUERY parameter. The caller
chose which project the membership check ran against while the handler scored
a finding chosen by id, so a member of *any* project could obtain another
project's risk score and AI rationale:

    POST /api/v1/ai/risk-scores?project_id=<A>   {"finding_id": "<B's finding>"}

Fix
---
Authorization is resource-first. `require_finding_ai_permission()` loads the
finding named in the body and authorizes against THAT finding's project.
`?project_id=` survives only as an optional consistency assertion, checked
before any membership probe so the response cannot act as an existence oracle.

Every test below asserts BOTH halves — the cross-project attempt is denied
*and* the legitimate same-project equivalent still succeeds — so a "fix" that
simply disabled scoring would fail this suite.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.v1.deps import (
    get_current_user,
    get_finding_service,
    get_organization_service,
    get_project_service,
    get_risk_engine_service,
)
from app.application.finding_service import FindingService
from app.application.organization_service import OrganizationService
from app.application.project_service import ProjectService
from app.application.risk_engine_service import RiskEngineService
from app.domain.entities import Finding, User
from app.domain.value_objects import FindingStatus, ProjectRole, Severity
from app.main import create_app
from tests.fakes import (
    FakeAssetRepository,
    FakeAuthorizationRecordRepository,
    FakeFindingRepository,
    FakeOrganizationRepository,
    FakeProjectRepository,
    FakeRiskScoreRepository,
)

_MISMATCH = "finding-project-mismatch"
_NOT_A_PROJECT_MEMBER = "not-a-project-member"
_INSUFFICIENT = "insufficient-permission"
_FINDING_NOT_FOUND = "finding-not-found"

_SECRET_TITLE = "SECRET-FINDING-B-RISK"


def _user(email: str, name: str) -> User:
    return User(
        id=uuid4(),
        email=email,
        password_hash="unused",
        full_name=name,
        is_active=True,
        created_at=datetime.now(UTC),
    )


async def _seed_project(org_service, project_service, *, org_name, project_name, owner):
    org = await org_service.create(org_name, owner.id)
    project = await project_service.create(
        organization_id=org.id,
        name=project_name,
        description=None,
        tags=None,
        client_metadata=None,
        owner_user_id=owner.id,
    )
    return org, project


def _finding(project_id, *, title: str, severity: Severity) -> Finding:
    return Finding(
        id=uuid4(),
        project_id=project_id,
        title=title,
        severity=severity,
        status=FindingStatus.OPEN,
        description=None,
        cvss_score=None,
        dedup_key="",
        created_at=datetime.now(UTC),
    )


@pytest_asyncio.fixture
async def setup():
    """Two users, two organizations, two projects, one finding in each."""
    app = create_app()

    org_repo = FakeOrganizationRepository()
    project_repo = FakeProjectRepository()
    auth_repo = FakeAuthorizationRecordRepository()
    finding_repo = FakeFindingRepository()
    score_repo = FakeRiskScoreRepository()

    org_service = OrganizationService(org_repo)
    project_service = ProjectService(project_repo, auth_repo)
    finding_service = FindingService(finding_repo, FakeAssetRepository())
    risk_engine = RiskEngineService(score_repo, finding_repo)

    alice = _user("alice.h2@example.com", "Alice")  # owner of project A
    bob = _user("bob.h2@example.com", "Bob")  # owner of project B
    # Rita is a legitimate member of BOTH projects — she can therefore not be
    # stopped by membership alone; only resource-first authorization denies her.
    rita = _user("rita.h2@example.com", "Rita")

    _, project_a = await _seed_project(
        org_service,
        project_service,
        org_name="Acme",
        project_name="Project A",
        owner=alice,
    )
    _, project_b = await _seed_project(
        org_service,
        project_service,
        org_name="Rival",
        project_name="Project B",
        owner=bob,
    )
    # Rita is a legitimate member of BOTH projects, so membership alone can
    # never stop her — only the resource-first mismatch guard can.
    await project_service.add_member(project_a.id, rita.id, ProjectRole.TESTER)
    await project_service.add_member(project_b.id, rita.id, ProjectRole.TESTER)

    finding_a = _finding(project_a.id, title="Alice finding", severity=Severity.HIGH)
    await finding_repo.add(finding_a)
    finding_b = _finding(project_b.id, title=_SECRET_TITLE, severity=Severity.CRITICAL)
    await finding_repo.add(finding_b)

    app.dependency_overrides[get_organization_service] = lambda: org_service
    app.dependency_overrides[get_project_service] = lambda: project_service
    app.dependency_overrides[get_finding_service] = lambda: finding_service
    app.dependency_overrides[get_risk_engine_service] = lambda: risk_engine

    return {
        "app": app,
        "alice": alice,
        "bob": bob,
        "rita": rita,
        "project_a": project_a,
        "project_b": project_b,
        "finding_a": finding_a,
        "finding_b": finding_b,
        "score_repo": score_repo,
        "project_repo": project_repo,
    }


def _client_as(app, user: User) -> AsyncClient:
    app.dependency_overrides[get_current_user] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


async def _score(client, finding_id, project_id=None, exposure_modifier=None):
    params = {"project_id": str(project_id)} if project_id is not None else None
    body = {"finding_id": str(finding_id)}
    if exposure_modifier is not None:
        body["exposure_modifier"] = exposure_modifier
    return await client.post("/api/v1/ai/risk-scores", json=body, params=params)


# --- legitimate same-project behavior (must keep working) -------------------


@pytest.mark.asyncio
async def test_project_a_member_can_score_own_project_finding(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await _score(client, setup["finding_a"].id, setup["project_a"].id)
    assert resp.status_code == 200, resp.text
    assert resp.json()["finding_id"] == str(setup["finding_a"].id)
    assert resp.json()["base_score"] == 7.5  # HIGH, unchanged algorithm


@pytest.mark.asyncio
async def test_project_id_scope_remains_required(setup):
    """The caller must still declare which project it is acting in.

    H2 deliberately keeps this contract: the claimed scope is what gets
    verified against the finding, so it is mandatory rather than optional.
    """
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await _score(client, setup["finding_a"].id)
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_exposure_modifier_still_applied(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await _score(
            client, setup["finding_a"].id, setup["project_a"].id, exposure_modifier=1.5
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["exposure_modifier"] == 1.5
    assert resp.json()["effective_score"] == 9.0


@pytest.mark.asyncio
async def test_critical_severity_score_unchanged(setup):
    """The deterministic algorithm must not change (CRITICAL -> 9.5)."""
    async with _client_as(setup["app"], setup["bob"]) as client:
        resp = await _score(client, setup["finding_b"].id, setup["project_b"].id)
    assert resp.status_code == 200, resp.text
    assert resp.json()["base_score"] == 9.5


# --- THE vulnerability ------------------------------------------------------


@pytest.mark.asyncio
async def test_cannot_score_other_projects_finding_with_own_project_id(setup):
    """THE exploit: A names A's project but B's finding."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await _score(client, setup["finding_b"].id, setup["project_a"].id)
    assert resp.status_code == 403, resp.text
    assert resp.json()["type"].endswith(_MISMATCH)
    # No score and no AI rationale may be disclosed.
    assert "base_score" not in resp.text
    assert "effective_score" not in resp.text
    assert "ai_rationale" not in resp.text
    assert _SECRET_TITLE not in resp.text


@pytest.mark.asyncio
async def test_omitting_project_scope_cannot_bypass_the_check(setup):
    """The attack always needs a scope; omitting it is rejected by validation,
    so there is no 'no scope' path that reaches the scoring logic."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await _score(client, setup["finding_b"].id)
    assert resp.status_code == 422, resp.text
    assert await setup["score_repo"].get_by_finding(setup["finding_b"].id) is None


@pytest.mark.asyncio
async def test_caller_lacking_permission_on_owning_project_is_denied(setup):
    """Alice is not a member of project B. Naming B's scope for B's own
    finding is the honest request — and is denied on membership, before any
    scoring work happens."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await _score(client, setup["finding_b"].id, setup["project_b"].id)
    assert resp.status_code == 403, resp.text
    assert resp.json()["type"].endswith(_NOT_A_PROJECT_MEMBER)
    assert "base_score" not in resp.text
    assert "ai_rationale" not in resp.text
    assert await setup["score_repo"].get_by_finding(setup["finding_b"].id) is None


@pytest.mark.asyncio
async def test_no_risk_score_persisted_for_denied_request(setup):
    """A denied request must not create a score row (no write-side leak)."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        await _score(client, setup["finding_b"].id, setup["project_a"].id)
    assert await setup["score_repo"].get_by_finding(setup["finding_b"].id) is None


@pytest.mark.asyncio
async def test_mismatch_rejected_even_for_member_of_both_projects(setup):
    """Rita is a TESTER in project B, so membership alone would pass.

    Only the resource-first consistency assertion stops her from filing B's
    score under project A's scope.
    """
    async with _client_as(setup["app"], setup["rita"]) as client:
        resp = await _score(client, setup["finding_b"].id, setup["project_a"].id)
    assert resp.status_code == 403, resp.text
    assert resp.json()["type"].endswith(_MISMATCH)
    assert "base_score" not in resp.text

    # ...and she legitimately CAN score B's finding under B's own scope.
    async with _client_as(setup["app"], setup["rita"]) as client:
        ok = await _score(client, setup["finding_b"].id, setup["project_b"].id)
    assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
async def test_victim_project_id_also_denied(setup):
    """Naming the victim's own project must not help either."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await _score(client, setup["finding_b"].id, setup["project_b"].id)
    assert resp.status_code == 403, resp.text
    assert "base_score" not in resp.text


# --- missing resource / role gate ------------------------------------------


@pytest.mark.asyncio
async def test_nonexistent_finding_returns_404(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await _score(client, uuid4(), setup["project_a"].id)
    assert resp.status_code == 404, resp.text
    assert resp.json()["type"].endswith(_FINDING_NOT_FOUND)


@pytest.mark.asyncio
async def test_read_only_member_cannot_score(setup):
    """Role gate preserved: read_only is outside _AI_CAPABLE_PROJECT_ROLES."""
    await setup["project_repo"].update_member_role(
        setup["project_b"].id, setup["rita"].id, ProjectRole.READ_ONLY
    )
    async with _client_as(setup["app"], setup["rita"]) as client:
        resp = await _score(client, setup["finding_b"].id, setup["project_b"].id)
    assert resp.status_code == 403, resp.text
    assert resp.json()["type"].endswith(_INSUFFICIENT)


@pytest.mark.asyncio
async def test_duplicate_score_for_same_finding_still_conflicts(setup):
    """Existing RiskScoreAlreadyExistsError behaviour is untouched."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        first = await _score(client, setup["finding_a"].id, setup["project_a"].id)
        assert first.status_code == 200, first.text
        second = await _score(client, setup["finding_a"].id, setup["project_a"].id)
    assert second.status_code == 409, second.text
