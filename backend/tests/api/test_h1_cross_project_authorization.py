"""
H1 security hotfix — cross-project IDOR regression tests (API level).

Vulnerabilities fixed
---------------------
1. Workflow routes keyed by resource id (``/workflows/{workflow_id}``,
   ``/workflows/steps/{step_id}``, ``/workflow-executions/{execution_id}``)
   authorized via ``require_project_role()``. That dependency binds
   ``project_id``, and because those paths contain no ``{project_id}``
   segment FastAPI resolved it as a QUERY parameter. A caller could therefore
   pass ``?project_id=<any project they belong to>`` and have the membership
   check run against THAT project while the handler loaded a DIFFERENT
   workflow by id — reading, mutating, or deleting another project's workflow.

2. Evidence read routes keyed by ``{evidence_id}`` used
   ``require_finding_view_permission()``, which binds ``finding_id`` — also a
   query parameter on those routes. Supplying a ``finding_id`` the caller
   legitimately owned authorized access to ANY evidence id, leaking another
   project's evidence metadata and content.

Every test below uses two separate users and two separate projects and asserts
both the denial path (cross-project) and the allowed path (same project), so a
fix that simply breaks authorization would fail the suite.

Authorization is resource-first now: the addressed resource is loaded, its
owning project is derived from the resource, and only then is membership
checked. A caller-supplied ``project_id`` is never consulted — so these tests
also prove that passing it does not help an attacker.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.v1.deps import (
    get_current_user,
    get_evidence_service,
    get_finding_service,
    get_organization_service,
    get_project_service,
    get_workflow_service,
    get_workflow_step_repository,
)
from app.application.evidence_service import EvidenceService
from app.application.finding_service import FindingService
from app.application.organization_service import OrganizationService
from app.application.project_service import ProjectService
from app.application.workflow_service import NullWorkflowTaskDispatcher, WorkflowService
from app.domain.entities import (
    Finding,
    OrganizationMember,
    User,
    WorkflowExecution,
    WorkflowStep,
)
from app.domain.value_objects import (
    EvidenceType,
    ScanStatus,
    Severity,
    WorkflowStepType,
)
from app.infrastructure.storage.evidence_store import EvidenceStore
from app.main import create_app
from tests.fakes import (
    FakeAssetRepository,
    FakeAuthorizationRecordRepository,
    FakeEvidenceRepository,
    FakeFindingRepository,
    FakeOrganizationRepository,
    FakeProjectRepository,
    FakeWorkflowExecutionRepository,
    FakeWorkflowRepository,
    FakeWorkflowStepRepository,
)

_NOT_A_PROJECT_MEMBER = "https://specter.ai/errors/not-a-project-member"
_NOT_FOUND = "not-found"

_SECRET_WORKFLOW_NAME = "SECRET-WF-B"
_SECRET_STEP_NAME = "SECRET-STEP-B"
_SECRET_EVIDENCE_BODY = "TOP SECRET EVIDENCE OF PROJECT B"
_SECRET_FINDING_TITLE = "SECRET-FINDING-B"


def _user(email: str, name: str) -> User:
    return User(
        id=uuid4(),
        email=email,
        password_hash="unused",
        full_name=name,
        is_active=True,
        created_at=datetime.now(UTC),
    )


async def _seed_project(
    org_service: OrganizationService,
    project_service: ProjectService,
    *,
    org_name: str,
    project_name: str,
    owner: User,
) -> tuple[OrganizationMember, object]:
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


@pytest_asyncio.fixture
async def setup(tmp_path):
    """Two users, two organizations, two projects — plus the resources each owns."""
    app = create_app()

    org_repo = FakeOrganizationRepository()
    project_repo = FakeProjectRepository()
    auth_repo = FakeAuthorizationRecordRepository()
    workflow_repo = FakeWorkflowRepository()
    step_repo = FakeWorkflowStepRepository()
    execution_repo = FakeWorkflowExecutionRepository()
    finding_repo = FakeFindingRepository()
    evidence_repo = FakeEvidenceRepository()

    org_service = OrganizationService(org_repo)
    project_service = ProjectService(project_repo, auth_repo)
    workflow_service = WorkflowService(
        workflow_repo, step_repo, execution_repo, NullWorkflowTaskDispatcher()
    )

    alice = _user("alice.h1@example.com", "Alice")  # owner of project A
    bob = _user("bob.h1@example.com", "Bob")  # owner of project B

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

    # --- Bob's resources inside project B -----------------------------------
    workflow_b = await workflow_service.create(
        project_id=project_b.id,
        name=_SECRET_WORKFLOW_NAME,
        description="owned by bob",
        created_by=bob.id,
    )
    step_b = WorkflowStep(
        id=uuid4(),
        workflow_id=workflow_b.id,
        step_type=WorkflowStepType.SCAN,
        plugin="echo",
        name=_SECRET_STEP_NAME,
        order=1,
    )
    await step_repo.add(step_b)

    execution_b = WorkflowExecution(
        id=uuid4(),
        workflow_id=workflow_b.id,
        project_id=project_b.id,
        initiated_by=bob.id,
        status=ScanStatus.QUEUED,
        created_at=datetime.now(UTC),
    )
    await execution_repo.create(execution_b)

    finding_b = Finding(
        id=uuid4(),
        project_id=project_b.id,
        title=_SECRET_FINDING_TITLE,
        severity=Severity.CRITICAL,
        status=None,
        dedup_key="",
        created_at=datetime.now(UTC),
    )
    await finding_repo.add(finding_b)

    evidence_service = EvidenceService(
        evidence_repo,
        EvidenceStore(str(tmp_path)),
        finding_repo,
    )
    evidence_b = await evidence_service.attach(
        finding_id=finding_b.id,
        content=_SECRET_EVIDENCE_BODY.encode(),
        evidence_type=EvidenceType.RAW_LOG,
        filename="secret.txt",
        collected_by=bob.id,
    )

    # --- Alice's own finding inside project A (a legitimately ownable id) ---
    finding_a = Finding(
        id=uuid4(),
        project_id=project_a.id,
        title="Alice finding",
        severity=Severity.LOW,
        status=None,
        dedup_key="",
        created_at=datetime.now(UTC),
    )
    await finding_repo.add(finding_a)

    app.dependency_overrides[get_organization_service] = lambda: org_service
    app.dependency_overrides[get_project_service] = lambda: project_service
    app.dependency_overrides[get_workflow_service] = lambda: workflow_service
    app.dependency_overrides[get_workflow_step_repository] = lambda: step_repo
    app.dependency_overrides[get_evidence_service] = lambda: evidence_service
    app.dependency_overrides[get_finding_service] = lambda: FindingService(
        finding_repo, FakeAssetRepository()
    )

    return {
        "app": app,
        "alice": alice,
        "bob": bob,
        "project_a": project_a,
        "project_b": project_b,
        "workflow_b": workflow_b,
        "step_b": step_b,
        "execution_b": execution_b,
        "finding_a": finding_a,
        "finding_b": finding_b,
        "evidence_b": evidence_b,
    }


def _client_as(app, user: User) -> AsyncClient:
    app.dependency_overrides[get_current_user] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


# --- Workflow read ---------------------------------------------------------


@pytest.mark.asyncio
async def test_alice_cannot_read_bobs_workflow_passing_her_own_project_id(setup):
    """THE core exploit: cross-project read while supplying project A."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(
            f"/api/v1/workflows/{setup['workflow_b'].id}",
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 403, resp.text
    assert resp.json()["type"] == _NOT_A_PROJECT_MEMBER
    assert _SECRET_WORKFLOW_NAME not in resp.text


@pytest.mark.asyncio
async def test_alice_cannot_read_bobs_workflow_without_project_id(setup):
    """Same request shape minus the query param must still be denied."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(f"/api/v1/workflows/{setup['workflow_b'].id}")
    assert resp.status_code == 403, resp.text
    assert _SECRET_WORKFLOW_NAME not in resp.text


@pytest.mark.asyncio
async def test_bob_can_read_his_own_workflow(setup):
    """The fix must not break legitimate same-project access."""
    async with _client_as(setup["app"], setup["bob"]) as client:
        resp = await client.get(f"/api/v1/workflows/{setup['workflow_b'].id}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == _SECRET_WORKFLOW_NAME


@pytest.mark.asyncio
async def test_bob_can_read_his_own_workflow_with_project_id(setup):
    """A redundant ?project_id= must not change the outcome for the owner."""
    async with _client_as(setup["app"], setup["bob"]) as client:
        resp = await client.get(
            f"/api/v1/workflows/{setup['workflow_b'].id}",
            params={"project_id": str(setup["project_b"].id)},
        )
    assert resp.status_code == 200, resp.text


# --- Workflow mutation -----------------------------------------------------


@pytest.mark.asyncio
async def test_alice_cannot_rename_bobs_workflow(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.patch(
            f"/api/v1/workflows/{setup['workflow_b'].id}",
            json={"name": "HIJACKED"},
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 403, resp.text
    assert "HIJACKED" not in resp.text


@pytest.mark.asyncio
async def test_alice_cannot_delete_bobs_workflow(setup):
    """Regression for the original proof: DELETE used to return 204."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.delete(
            f"/api/v1/workflows/{setup['workflow_b'].id}",
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 403, resp.text

    # and the workflow must still exist
    async with _client_as(setup["app"], setup["bob"]) as client:
        still = await client.get(f"/api/v1/workflows/{setup['workflow_b'].id}")
    assert still.status_code == 200
    assert still.json()["name"] == _SECRET_WORKFLOW_NAME


@pytest.mark.asyncio
async def test_alice_cannot_activate_or_archive_bobs_workflow(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        act = await client.post(
            f"/api/v1/workflows/{setup['workflow_b'].id}/activate",
            params={"project_id": str(setup["project_a"].id)},
        )
        arc = await client.post(
            f"/api/v1/workflows/{setup['workflow_b'].id}/archive",
            params={"project_id": str(setup["project_a"].id)},
        )
    assert act.status_code == 403, act.text
    assert arc.status_code == 403, arc.text


@pytest.mark.asyncio
async def test_alice_cannot_list_bobs_workflow_steps(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(
            f"/api/v1/workflows/{setup['workflow_b'].id}/steps",
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 403, resp.text
    assert _SECRET_STEP_NAME not in resp.text


@pytest.mark.asyncio
async def test_alice_cannot_add_a_step_to_bobs_workflow(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.post(
            f"/api/v1/workflows/{setup['workflow_b'].id}/steps",
            json={"name": "injected", "plugin": "echo", "order": 2},
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
async def test_alice_cannot_list_bobs_workflow_executions(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(
            f"/api/v1/workflows/{setup['workflow_b'].id}/executions",
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 403, resp.text


# --- Workflow steps (authorized via parent workflow) -----------------------


@pytest.mark.asyncio
async def test_alice_cannot_read_bobs_step_via_step_id(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.patch(
            f"/api/v1/workflows/steps/{setup['step_b'].id}",
            json={"name": "HIJACKED-STEP"},
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 403, resp.text
    assert "HIJACKED-STEP" not in resp.text


@pytest.mark.asyncio
async def test_alice_cannot_delete_bobs_step(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.delete(
            f"/api/v1/workflows/steps/{setup['step_b'].id}",
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 403, resp.text

    async with _client_as(setup["app"], setup["bob"]) as client:
        steps = await client.get(f"/api/v1/workflows/{setup['workflow_b'].id}/steps")
    assert steps.status_code == 200
    assert [s["name"] for s in steps.json()["items"]] == [_SECRET_STEP_NAME]


@pytest.mark.asyncio
async def test_bob_can_update_and_delete_his_own_step(setup):
    async with _client_as(setup["app"], setup["bob"]) as client:
        ok = await client.patch(
            f"/api/v1/workflows/steps/{setup['step_b'].id}",
            json={"name": "renamed-by-owner"},
        )
        assert ok.status_code == 200, ok.text
        gone = await client.delete(f"/api/v1/workflows/steps/{setup['step_b'].id}")
    assert gone.status_code == 204, gone.text


@pytest.mark.asyncio
async def test_unknown_step_id_returns_404_not_403(setup):
    """A step id that does not exist must not fall through to membership."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.delete(
            f"/api/v1/workflows/steps/{uuid4()}",
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 404, resp.text
    assert "workflow-step-not-found" in resp.json()["type"]


# --- Workflow executions ---------------------------------------------------


@pytest.mark.asyncio
async def test_alice_cannot_read_bobs_workflow_execution(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(
            f"/api/v1/workflow-executions/{setup['execution_b'].id}",
            params={"project_id": str(setup["project_a"].id)},
        )
    assert resp.status_code == 403, resp.text
    # the 403 Problem Details echoes the caller's own request URL in instance;
    # what must not appear is bob's data.
    assert setup["project_b"].id.hex not in resp.text


@pytest.mark.asyncio
async def test_bob_can_read_his_own_workflow_execution(setup):
    async with _client_as(setup["app"], setup["bob"]) as client:
        resp = await client.get(f"/api/v1/workflow-executions/{setup['execution_b'].id}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == str(setup["execution_b"].id)


@pytest.mark.asyncio
async def test_unknown_execution_returns_404(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(f"/api/v1/workflow-executions/{uuid4()}")
    assert resp.status_code == 404, resp.text


# --- Evidence --------------------------------------------------------------


@pytest.mark.asyncio
async def test_alice_cannot_download_bobs_evidence_with_her_own_finding_id(setup):
    """THE second core exploit: content leak via ?finding_id= spoofing."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(
            f"/api/v1/evidence/{setup['evidence_b'].id}/download",
            params={"finding_id": str(setup["finding_a"].id)},
        )
    assert resp.status_code == 403, resp.text
    assert _SECRET_EVIDENCE_BODY not in resp.text


@pytest.mark.asyncio
async def test_alice_cannot_read_bobs_evidence_metadata(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(
            f"/api/v1/evidence/{setup['evidence_b'].id}",
            params={"finding_id": str(setup["finding_a"].id)},
        )
    assert resp.status_code == 403, resp.text
    assert _SECRET_EVIDENCE_BODY not in resp.text
    assert setup["evidence_b"].content_hash not in resp.text


@pytest.mark.asyncio
async def test_evidence_spoof_attempt_via_bobs_finding_id_also_denied(setup):
    """Passing the victim's OWN finding_id must not help either."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(
            f"/api/v1/evidence/{setup['evidence_b'].id}/download",
            params={"finding_id": str(setup["finding_b"].id)},
        )
    assert resp.status_code == 403, resp.text
    assert _SECRET_EVIDENCE_BODY not in resp.text


@pytest.mark.asyncio
async def test_alice_cannot_list_bobs_finding_evidence(setup):
    """The finding-scoped evidence list must stay project-scoped."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(f"/api/v1/findings/{setup['finding_b'].id}/evidence")
    assert resp.status_code == 403, resp.text
    assert _SECRET_EVIDENCE_BODY not in resp.text


@pytest.mark.asyncio
async def test_bob_can_read_and_download_his_own_evidence(setup):
    async with _client_as(setup["app"], setup["bob"]) as client:
        meta = await client.get(f"/api/v1/evidence/{setup['evidence_b'].id}")
        body = await client.get(f"/api/v1/evidence/{setup['evidence_b'].id}/download")
    assert meta.status_code == 200, meta.text
    assert body.status_code == 200, body.text
    assert _SECRET_EVIDENCE_BODY in body.text


@pytest.mark.asyncio
async def test_unknown_evidence_returns_404(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(f"/api/v1/evidence/{uuid4()}")
    assert resp.status_code == 404, resp.text


# --- Authorization records (already path-scoped — must stay correct) -------


@pytest.mark.asyncio
async def test_alice_cannot_read_bobs_authorization_records(setup):
    """`/projects/{project_id}/authorization` binds project_id from the PATH,
    so it was never vulnerable. This guards against regression."""
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(f"/api/v1/projects/{setup['project_b'].id}/authorization")
    assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
async def test_alice_can_read_her_own_authorization_records(setup):
    async with _client_as(setup["app"], setup["alice"]) as client:
        resp = await client.get(f"/api/v1/projects/{setup['project_a'].id}/authorization")
    assert resp.status_code == 200, resp.text
