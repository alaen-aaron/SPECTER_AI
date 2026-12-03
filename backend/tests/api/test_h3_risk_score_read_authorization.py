"""
H3 security hotfix — `GET /ai/risk-scores/{score_id}` read authorization.

Vulnerability
-------------
The route declared only `get_current_user`: no membership check of any kind.
Because a risk score is addressed purely by its UUID, ANY authenticated user
could read ANY project's score — disclosing `base_score`, `effective_score`
and `ai_rationale`. Verified live before this hotfix (H2 investigation):

    A (not a member of B's project) -> GET /ai/risk-scores/{B's score} -> 200

Fix
---
`require_risk_score_view_permission()` resolves the owning project from stored
rows and checks membership against it:

    score_id -> RiskScore -> score.finding_id -> Finding -> finding.project_id

`risk_scores.finding_id` is a NOT NULL FK to `findings.id`, so the finding is
the score's authoritative owner. No caller-supplied project is consulted.

Each test asserts BOTH halves — the denial AND that no score data leaked, and
that an authorized member still gets the full response — so a "fix" that simply
broke the endpoint would fail this suite.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.v1.deps import (
    get_current_user,
    get_finding_repository,
    get_organization_service,
    get_project_service,
    get_risk_engine_service,
)
from app.application.organization_service import OrganizationService
from app.application.project_service import ProjectService
from app.application.risk_engine_service import RiskEngineService
from app.domain.entities import Finding, User
from app.domain.llm_provider import LLMResponse
from app.domain.value_objects import FindingStatus, ProjectRole, Severity
from app.main import create_app
from tests.fakes import (
    FakeAuthorizationRecordRepository,
    FakeFindingRepository,
    FakeOrganizationRepository,
    FakeProjectRepository,
    FakeRiskScoreRepository,
)

_NOT_A_PROJECT_MEMBER = "not-a-project-member"
_RISK_SCORE_NOT_FOUND = "risk-score-not-found"

_SECRET_RATIONALE = "SECRET-RATIONALE-OF-PROJECT-B"
_SECRET_FINDING_TITLE = "SECRET-FINDING-B-H3"

# Every field a denied response must never contain.
_LEAK_MARKERS = ("base_score", "effective_score", "ai_rationale", "exposure_modifier")


class _StubLLM:
    """Minimal LLMProvider so the fixture produces a real, checkable
    `ai_rationale` instead of None — a leak assertion on `None` proves
    nothing."""

    async def complete(self, messages, response_schema=None) -> LLMResponse:
        return LLMResponse(content=_SECRET_RATIONALE, model="stub")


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
    """Two users, two organizations, two projects, one finding + score each."""
    app = create_app()

    org_repo = FakeOrganizationRepository()
    project_repo = FakeProjectRepository()
    auth_repo = FakeAuthorizationRecordRepository()
    finding_repo = FakeFindingRepository()
    score_repo = FakeRiskScoreRepository()

    org_service = OrganizationService(org_repo)
    project_service = ProjectService(project_repo, auth_repo)
    risk_engine = RiskEngineService(score_repo, finding_repo, _StubLLM())

    alice = _user("alice.h3@example.com", "Alice")  # owner of project A
    bob = _user("bob.h3@example.com", "Bob")  # owner of project B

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
    # create(owner_user_id=...) already adds the owner as ProjectRole.OWNER.
    # Rita is a member of BOTH projects, so membership alone cannot stop her.
    rita = _user("rita.h3@example.com", "Rita")
    await project_service.add_member(project_a.id, rita.id, ProjectRole.TESTER)
    await project_service.add_member(project_b.id, rita.id, ProjectRole.TESTER)

    finding_a = _finding(project_a.id, title="Alice finding", severity=Severity.HIGH)
    await finding_repo.add(finding_a)
    finding_b = _finding(project_b.id, title=_SECRET_FINDING_TITLE, severity=Severity.CRITICAL)
    await finding_repo.add(finding_b)

    # Real scores, produced through the real service path (so the H2
    # expected_project_id guard is exercised on the way in).
    score_a = await risk_engine.compute_risk_score(finding_a.id, expected_project_id=project_a.id)
    score_b = await risk_engine.compute_risk_score(finding_b.id, expected_project_id=project_b.id)

    app.dependency_overrides[get_organization_service] = lambda: org_service
    app.dependency_overrides[get_project_service] = lambda: project_service
    app.dependency_overrides[get_risk_engine_service] = lambda: risk_engine
    app.dependency_overrides[get_finding_repository] = lambda: finding_repo

    return {
        "app": app,
        "alice": alice,
        "bob": bob,
        "rita": rita,
        "project_a": project_a,
        "project_b": project_b,
        "finding_a": finding_a,
        "finding_b": finding_b,
        "score_a": score_a,
        "score_b": score_b,
        "score_repo": score_repo,
        "finding_repo": finding_repo,
    }


def _client_as(app, user: User) -> AsyncClient:
    app.dependency_overrides[get_current_user] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


def _anon_client(app) -> AsyncClient:
    """No `get_current_user` override at all -> the real auth dependency runs."""
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


def _assert_no_leak(resp) -> None:
    body = resp.text
    leaked = [m for m in _LEAK_MARKERS if m in body]
    assert not leaked, f"denied response leaked {leaked}: {body[:300]}"
    assert _SECRET_RATIONALE not in body
    assert _SECRET_FINDING_TITLE not in body


# --- authorized access is preserved ----------------------------------------


@pytest.mark.asyncio
async def test_member_can_read_own_projects_score(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(f"/api/v1/ai/risk-scores/{setup['score_a'].id}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # Response schema must be unchanged.
    assert body["id"] == str(setup["score_a"].id)
    assert body["finding_id"] == str(setup["finding_a"].id)
    assert body["base_score"] == 7.5
    assert body["exposure_modifier"] == 0.0
    assert body["effective_score"] == 7.5
    assert body["review_status"] == "ai_drafted"
    assert body["source"] == "ai_rationale"
    # `computed_at` is server-defaulted by the DB (now()); the in-memory fake
    # repo stores the entity as built, so assert the key is present rather
    # than its value — this test is about response-shape compatibility.
    assert "computed_at" in body


@pytest.mark.asyncio
async def test_owner_of_project_b_can_read_bobs_score_with_rationale(setup):
    """The authorized payload really does carry the rationale — so the leak
    assertions below are meaningful."""
    async with _client_as(setup["app"], setup["bob"]) as client:
        resp = await client.get(f"/api/v1/ai/risk-scores/{setup['score_b'].id}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["base_score"] == 9.5
    assert body["ai_rationale"] == _SECRET_RATIONALE


@pytest.mark.asyncio
async def test_member_of_both_projects_may_read_both_scores(setup):
    """Membership in the OWNING project is the criterion."""
    async with _client_as(setup["app"], setup["rita"]) as client:
        a = await client.get(f"/api/v1/ai/risk-scores/{setup['score_a'].id}")
        b = await client.get(f"/api/v1/ai/risk-scores/{setup['score_b'].id}")
    assert a.status_code == 200, a.text
    assert b.status_code == 200, b.text


# --- the vulnerability ------------------------------------------------------


@pytest.mark.asyncio
async def test_project_a_member_cannot_read_project_b_score_by_uuid(setup):
    """THE exploit: A knows B's score UUID and reads it."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(f"/api/v1/ai/risk-scores/{setup['score_b'].id}")
    assert resp.status_code == 403, resp.text
    assert resp.json()["type"].endswith(_NOT_A_PROJECT_MEMBER)
    _assert_no_leak(resp)


@pytest.mark.asyncio
async def test_user_with_no_membership_in_owning_project_is_denied(setup):
    """A user who is a member of NO project at all."""
    stranger = _user("stranger.h3@example.com", "Stranger")
    async with _client_as(setup["app"], stranger) as client:
        resp = await client.get(f"/api/v1/ai/risk-scores/{setup['score_b'].id}")
    assert resp.status_code == 403, resp.text
    assert resp.json()["type"].endswith(_NOT_A_PROJECT_MEMBER)
    _assert_no_leak(resp)


@pytest.mark.asyncio
async def test_query_project_param_cannot_override_ownership(setup):
    """Passing the caller's own project must not unlock someone else's score."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(
            f"/api/v1/ai/risk-scores/{setup['score_b'].id}",
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 403, resp.text
    _assert_no_leak(resp)


@pytest.mark.asyncio
async def test_malformed_score_id_is_rejected(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get("/api/v1/ai/risk-scores/not-a-uuid")
    assert resp.status_code == 422, resp.text


# --- authentication --------------------------------------------------------


@pytest.mark.asyncio
async def test_unauthenticated_caller_is_rejected(setup):
    async with _anon_client(setup["app"]) as client:
        resp = await client.get(f"/api/v1/ai/risk-scores/{setup['score_b'].id}")
    assert resp.status_code == 401, resp.text
    _assert_no_leak(resp)


@pytest.mark.asyncio
async def test_bogus_bearer_token_is_rejected(setup):
    async with _anon_client(setup["app"]) as client:
        resp = await client.get(
            f"/api/v1/ai/risk-scores/{setup['score_b'].id}",
            headers={"Authorization": "Bearer not-a-real-token"},
        )
    assert resp.status_code == 401, resp.text
    _assert_no_leak(resp)


# --- missing resources -----------------------------------------------------


@pytest.mark.asyncio
async def test_nonexistent_score_returns_404(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(f"/api/v1/ai/risk-scores/{uuid4()}")
    assert resp.status_code == 404, resp.text
    assert resp.json()["type"].endswith(_RISK_SCORE_NOT_FOUND)


@pytest.mark.asyncio
async def test_score_whose_finding_is_missing_returns_404(setup):
    """Defensive branch: the FK is CASCADE so this should be unreachable, but
    an orphaned score must fail closed rather than authorize against nothing."""
    from app.domain.entities import RiskScore
    from app.domain.value_objects import AIOutputReviewStatus, RiskScoreSource

    orphan_finding = _finding(setup["project_b"].id, title="orphaned", severity=Severity.LOW)
    await setup["finding_repo"].add(orphan_finding)

    score = RiskScore(
        id=uuid4(),
        finding_id=orphan_finding.id,
        base_score=1.0,
        exposure_modifier=0.0,
        ai_rationale=None,
        review_status=AIOutputReviewStatus.AI_DRAFTED,
        source=RiskScoreSource.COMPUTED,
    )
    await setup["score_repo"].create(score)
    # Drop the finding underneath the score, emulating a broken FK.
    setup["finding_repo"]._findings.pop(orphan_finding.id, None)

    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(f"/api/v1/ai/risk-scores/{score.id}")
    assert resp.status_code == 404, resp.text
    assert "finding-not-found" in resp.json()["type"]
