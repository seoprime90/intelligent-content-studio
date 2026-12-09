"""CP07-PR2-C tests: Workflow API, RBAC, isolation, domain /decide sync, and wakeup ordering."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import Header
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_workflow_wakeup_bus
from icpe.config import Settings, get_settings
from icpe.db.models import (
    Article,
    ArticleSeoEnrichment,
    ContentBrief,
    ContentProject,
    Recommendation,
    Site,
    Tenant,
)
from icpe.db.workflow_models import (
    WorkflowApprovalRequest,
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowRun,
    WorkflowStepRun,
)
from icpe.security import TenantContext
from icpe.security.auth import get_authoritative_tenant_context, get_tenant_context


def _install_role_headers(api_client: AsyncClient, *, workflows_enabled: bool = True) -> None:
    app = api_client._transport.app  # type: ignore[attr-defined]

    async def _role_ctx(
        x_tenant_id: str = Header(alias="X-Tenant-Id"),
        x_dev_user: str = Header(default="actor", alias="X-Dev-User"),
        x_role: str = Header(default="editor", alias="X-Role"),
    ) -> TenantContext:
        return TenantContext(
            tenant_id=x_tenant_id,
            actor=x_dev_user,
            role=x_role,
            user_id=x_dev_user,
        )

    def _override_settings() -> Settings:
        return get_settings().model_copy(update={"cp07_workflows_enabled": workflows_enabled})

    app.dependency_overrides[get_tenant_context] = _role_ctx
    app.dependency_overrides[get_authoritative_tenant_context] = _role_ctx
    app.dependency_overrides[get_settings] = _override_settings


class _SpyWakeupBus:
    def __init__(self, timeline: list[str] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.timeline = timeline if timeline is not None else []

    async def publish_wakeup(self, *, job_id: str, tenant_id: str) -> bool:
        self.timeline.append("wakeup")
        self.calls.append((job_id, tenant_id))
        return True


_VALID_BRIEF_JSON = {
    "search_goal": "Inform users",
    "search_intent": "informational",
    "target_audience": "developers",
    "suggested_title": "Test Title",
    "seo_title": "Test SEO Title",
    "meta_description": "Test meta description",
    "outline": [{"heading": "Intro", "level": "h2", "key_points": ["point 1"]}],
    "tone_and_style": "professional",
    "suggested_word_count": 1200,
}


async def _seed_workflow_fixtures(
    db: AsyncSession,
    *,
    tenant_id: str = "ten_a",
    run_id: str = "wfr_1",
    project_id: str = "proj_1",
    site_id: str = "site_1",
    brief_id: str = "brf_1",
    article_id: str = "art_1",
    seo_id: str = "seo_1",
    rec_id: str = "rec_1",
    with_second_approval: bool = False,
    expires_delta: timedelta = timedelta(hours=72),
    required_role: str = "editor",
) -> None:
    now = datetime.now(UTC)
    db.add(Tenant(id=tenant_id, name=f"Tenant {tenant_id}"))
    await db.flush()
    db.add(
        Site(
            id=site_id,
            tenant_id=tenant_id,
            name="Test Site",
            domain=f"{tenant_id}.example.com",
            base_url=f"https://{tenant_id}.example.com",
        )
    )
    await db.flush()
    db.add(
        ContentProject(
            id=project_id,
            tenant_id=tenant_id,
            site_id=site_id,
            title="Test Project",
            status="draft",
        )
    )
    await db.flush()
    db.add(
        ContentBrief(
            id=brief_id,
            tenant_id=tenant_id,
            project_id=project_id,
            site_id=site_id,
            version=1,
            status="pending_approval",
            brief_json=_VALID_BRIEF_JSON,
        )
    )
    await db.flush()
    db.add(
        Article(
            id=article_id,
            tenant_id=tenant_id,
            project_id=project_id,
            site_id=site_id,
            brief_id=brief_id,
            version=1,
            status="pending_approval",
            title="Test Article",
            blocks_json=[],
            serialized_html="<p>test</p>",
            word_count=1,
        )
    )
    await db.flush()
    db.add(
        ArticleSeoEnrichment(
            id=seo_id,
            tenant_id=tenant_id,
            project_id=project_id,
            site_id=site_id,
            article_id=article_id,
            version=1,
            status="pending_approval",
            ready_for_handoff=False,
            seo_title="SEO Title",
            meta_description="Meta desc",
            slug="test-slug",
            focus_keyword="test",
            internal_links_json=[
                {
                    "target_page_id": "pg_1",
                    "target_url": f"https://{tenant_id}.example.com/target",
                    "target_title": "Target",
                    "anchor_text": "target",
                    "reason": "relevant",
                    "score": 0.9,
                    "approval_status": "pending",
                }
            ],
            external_links_json=[],
            validation_passed=True,
        )
    )
    db.add(
        Recommendation(
            id=rec_id,
            tenant_id=tenant_id,
            site_id=site_id,
            rec_type="content_gap",
            title="Rec 1",
            rationale="Do it",
            approval_status="pending",
        )
    )
    db.add(
        WorkflowDefinition(
            id=f"wfd_{tenant_id}",
            tenant_id=tenant_id,
            template_key="content_v1_keyword_to_wp_draft",
            name="V1",
            current_version=1,
            enabled=True,
        )
    )
    await db.flush()
    db.add(
        WorkflowDefinitionVersion(
            id=f"wfdv_{tenant_id}",
            tenant_id=tenant_id,
            definition_id=f"wfd_{tenant_id}",
            version=1,
            graph_json={},
            config_json={},
            created_by="system",
        )
    )
    await db.flush()
    db.add(
        WorkflowRun(
            id=run_id,
            tenant_id=tenant_id,
            definition_version_id=f"wfdv_{tenant_id}",
            project_id=project_id,
            site_id=site_id,
            status="waiting_approval",
            current_step_key="brief_approval",
            version=1,
            idempotency_key=f"idem_{run_id}",
        )
    )
    await db.flush()
    db.add(
        WorkflowStepRun(
            id=f"wfs_{run_id}_1",
            tenant_id=tenant_id,
            run_id=run_id,
            step_key="brief_approval",
            attempt=1,
            status="waiting_approval",
        )
    )
    db.add(
        WorkflowApprovalRequest(
            id=f"wfa_{run_id}_1",
            tenant_id=tenant_id,
            run_id=run_id,
            step_key="brief_approval",
            target_type="brief",
            target_id=brief_id,
            required_role=required_role,
            status="pending",
            version=1,
            approval_context_hash="ctx_1",
            requested_at=now,
            expires_at=now + expires_delta,
        )
    )
    if with_second_approval:
        db.add(
            WorkflowStepRun(
                id=f"wfs_{run_id}_2",
                tenant_id=tenant_id,
                run_id=run_id,
                step_key="article_approval",
                attempt=1,
                status="waiting_approval",
            )
        )
        db.add(
            WorkflowApprovalRequest(
                id=f"wfa_{run_id}_2",
                tenant_id=tenant_id,
                run_id=run_id,
                step_key="article_approval",
                target_type="article",
                target_id=article_id,
                required_role=required_role,
                status="pending",
                version=1,
                approval_context_hash="ctx_2",
                requested_at=now,
                expires_at=now + timedelta(hours=72),
            )
        )
    await db.commit()


@pytest.mark.asyncio
async def test_feature_flag_disabled_by_default_and_unauthenticated_rejected(
    api_client: AsyncClient,
) -> None:
    assert get_settings().cp07_workflows_enabled is False
    # Unauthenticated request fails closed (401/403/404)
    resp = await api_client.get("/api/v1/workflows")
    assert resp.status_code in (401, 403, 404)

    _install_role_headers(api_client, workflows_enabled=False)
    resp_disabled = await api_client.get(
        "/api/v1/workflows",
        headers={"X-Tenant-Id": "ten_a", "X-Role": "owner"},
    )
    assert resp_disabled.status_code == 404


@pytest.mark.asyncio
async def test_workflow_rbac_and_cross_tenant_isolation(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _seed_workflow_fixtures(db_session, tenant_id="ten_a", run_id="wfr_a")
    await _seed_workflow_fixtures(
        db_session,
        tenant_id="ten_b",
        run_id="wfr_b",
        project_id="proj_b",
        site_id="site_b",
        brief_id="brf_b",
        article_id="art_b",
        seo_id="seo_b",
        rec_id="rec_b",
    )
    _install_role_headers(api_client)

    # Viewer can read workflows & runs, but cannot start/pause/cancel/recover/decide
    r_list = await api_client.get(
        "/api/v1/workflow-runs",
        headers={"X-Tenant-Id": "ten_a", "X-Role": "viewer"},
    )
    assert r_list.status_code == 200
    assert [item["id"] for item in r_list.json()] == ["wfr_a"]

    r_pause_viewer = await api_client.post(
        "/api/v1/workflow-runs/wfr_a/pause",
        json={"expected_version": 1},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "viewer"},
    )
    assert r_pause_viewer.status_code == 403

    # Editor cannot call admin-only /recover
    r_recover_editor = await api_client.post(
        "/api/v1/workflow-runs/wfr_a/recover",
        json={"action": "cancel", "expected_version": 1},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_recover_editor.status_code == 403

    # Cross-tenant access to ten_b's run from ten_a returns 404
    r_cross = await api_client.get(
        "/api/v1/workflow-runs/wfr_b",
        headers={"X-Tenant-Id": "ten_a", "X-Role": "owner"},
    )
    assert r_cross.status_code == 404


@pytest.mark.asyncio
async def test_multi_approval_wakeup_ordering_and_commit_failure_safety(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed_workflow_fixtures(db_session, with_second_approval=True)
    _install_role_headers(api_client)
    app = api_client._transport.app  # type: ignore[attr-defined]
    timeline: list[str] = []
    spy = _SpyWakeupBus(timeline=timeline)
    app.dependency_overrides[get_workflow_wakeup_bus] = lambda: spy

    orig_commit = AsyncSession.commit

    async def _tracked_commit(self: AsyncSession) -> None:
        await orig_commit(self)
        timeline.append("commit")

    monkeypatch.setattr(AsyncSession, "commit", _tracked_commit)

    # 1. Approve first of two pending approvals: stays waiting_approval, NO wakeup
    r1 = await api_client.post(
        "/api/v1/workflow-approvals/wfa_wfr_1_1/decision",
        json={"decision": "approved", "expected_version": 1, "reason": "first"},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r1.status_code == 200
    assert spy.calls == []

    # 2. Stale expected_version fails with 409
    r_stale = await api_client.post(
        "/api/v1/workflow-approvals/wfa_wfr_1_1/decision",
        json={"decision": "approved", "expected_version": 1},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_stale.status_code == 409

    # 3. Approve final pending approval: commits FIRST, then publishes wakeup
    timeline.clear()
    r2 = await api_client.post(
        "/api/v1/workflow-approvals/wfa_wfr_1_2/decision",
        json={"decision": "approved", "expected_version": 1, "reason": "final"},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r2.status_code == 200
    assert spy.calls == [("wfr_1", "ten_a")]
    assert timeline == ["commit", "wakeup"]

    # 4. Failed DB commit NEVER publishes wakeup
    async def _failing_commit(_self: AsyncSession) -> None:
        raise OperationalError("SELECT 1", {}, Exception("simulated commit failure"))

    monkeypatch.setattr(AsyncSession, "commit", _failing_commit)
    spy.calls.clear()
    with pytest.raises(OperationalError):
        await api_client.post(
            "/api/v1/workflow-runs",
            json={
                "definition_id": "wfd_ten_a",
                "version": 1,
                "project_id": "proj_1",
                "site_id": "site_1",
                "idempotency_key": "idem_fail_commit",
            },
            headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
        )
    assert spy.calls == []


@pytest.mark.asyncio
async def test_seo_links_requires_link_decisions_and_lazy_expiry_commits_before_409(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _seed_workflow_fixtures(db_session, expires_delta=timedelta(minutes=-5))
    now = datetime.now(UTC)
    db_session.add(
        WorkflowStepRun(
            id="wfs_links",
            tenant_id="ten_a",
            run_id="wfr_1",
            step_key="seo_links_approval",
            attempt=1,
            status="waiting_approval",
        )
    )
    db_session.add(
        WorkflowApprovalRequest(
            id="wfa_links",
            tenant_id="ten_a",
            run_id="wfr_1",
            step_key="seo_links_approval",
            target_type="seo_links",
            target_id="seo_1",
            required_role="editor",
            status="pending",
            version=1,
            approval_context_hash="ctx_links",
            requested_at=now,
            expires_at=now + timedelta(hours=72),
        )
    )
    await db_session.commit()

    _install_role_headers(api_client)
    app = api_client._transport.app  # type: ignore[attr-defined]
    spy = _SpyWakeupBus()
    app.dependency_overrides[get_workflow_wakeup_bus] = lambda: spy

    # Missing link_decisions for seo_links fails with 422
    r_missing = await api_client.post(
        "/api/v1/workflow-approvals/wfa_links/decision",
        json={"decision": "approved", "expected_version": 1},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_missing.status_code == 422

    # Lazy expiry on wfa_wfr_1_1 persists expired + requires_attention AND returns 409 (no wakeup)
    r_exp = await api_client.post(
        "/api/v1/workflow-approvals/wfa_wfr_1_1/decision",
        json={"decision": "approved", "expected_version": 1},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_exp.status_code == 409
    assert r_exp.json()["detail"]["code"] == "approval_expired"
    assert spy.calls == []

    db_session.expire_all()
    run = (
        await db_session.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_1"))
    ).scalar_one()
    wfa_1 = (
        await db_session.execute(
            select(WorkflowApprovalRequest).where(WorkflowApprovalRequest.id == "wfa_wfr_1_1")
        )
    ).scalar_one()
    wfa_links = (
        await db_session.execute(
            select(WorkflowApprovalRequest).where(WorkflowApprovalRequest.id == "wfa_links")
        )
    ).scalar_one()
    assert run.status == "requires_attention"
    assert wfa_1.status == "expired"
    assert wfa_links.status == "cancelled"


@pytest.mark.asyncio
async def test_direct_domain_decide_sync_standalone_and_cancelled_fail_closed(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _seed_workflow_fixtures(db_session, with_second_approval=False)
    # Add a second standalone brief (no workflow correlation)
    db_session.add(
        ContentBrief(
            id="brf_standalone",
            tenant_id="ten_a",
            project_id="proj_1",
            site_id="site_1",
            version=2,
            status="pending_approval",
            brief_json=_VALID_BRIEF_JSON,
        )
    )
    await db_session.commit()

    _install_role_headers(api_client)
    app = api_client._transport.app  # type: ignore[attr-defined]
    spy = _SpyWakeupBus()
    app.dependency_overrides[get_workflow_wakeup_bus] = lambda: spy

    # 1. Direct domain /decide correlates with pending workflow approval and wakes up after commit
    r_brief = await api_client.post(
        "/api/v1/projects/proj_1/briefs/brf_1/decide",
        json={"decision": "approved", "note": "direct approve"},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_brief.status_code == 200
    assert spy.calls == [("wfr_1", "ten_a")]

    # 2. Standalone domain decision (no workflow history) succeeds without wakeup
    spy.calls.clear()
    r_standalone = await api_client.post(
        "/api/v1/projects/proj_1/briefs/brf_standalone/decide",
        json={"decision": "approved", "note": "standalone approve"},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_standalone.status_code == 200
    assert spy.calls == []

    # 3. Cancelled workflow history fails closed on direct domain /decide (409)
    now = datetime.now(UTC)
    db_session.add(
        WorkflowApprovalRequest(
            id="wfa_art_cancelled",
            tenant_id="ten_a",
            run_id="wfr_1",
            step_key="article_approval",
            target_type="article",
            target_id="art_1",
            required_role="editor",
            status="cancelled",
            version=2,
            approval_context_hash="ctx_c",
            requested_at=now,
            expires_at=now + timedelta(hours=72),
        )
    )
    await db_session.commit()

    r_art_fail = await api_client.post(
        "/api/v1/projects/proj_1/articles/art_1/decide",
        json={"decision": "approved", "note": "should fail closed"},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_art_fail.status_code == 409


@pytest.mark.asyncio
async def test_pause_resume_cancel_recover_and_lock_conflict_409(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _seed_workflow_fixtures(db_session, with_second_approval=False)
    _install_role_headers(api_client)
    app = api_client._transport.app  # type: ignore[attr-defined]
    spy = _SpyWakeupBus()
    app.dependency_overrides[get_workflow_wakeup_bus] = lambda: spy

    # Pause (v1 -> v2)
    r_pause = await api_client.post(
        "/api/v1/workflow-runs/wfr_1/pause",
        json={"expected_version": 1, "reason": "hold"},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_pause.status_code == 200
    assert r_pause.json()["status"] == "paused"
    assert r_pause.json()["version"] == 2

    # Resume with stale version fails 409
    r_res_stale = await api_client.post(
        "/api/v1/workflow-runs/wfr_1/resume",
        json={"expected_version": 1},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_res_stale.status_code == 409

    # Resume with v2 -> waiting_approval (since wfa_wfr_1_1 is still pending)
    r_res = await api_client.post(
        "/api/v1/workflow-runs/wfr_1/resume",
        json={"expected_version": 2},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_res.status_code == 200
    assert r_res.json()["status"] == "waiting_approval"

    # Cancel with v3 -> cancelled
    r_cancel = await api_client.post(
        "/api/v1/workflow-runs/wfr_1/cancel",
        json={"expected_version": 3, "reason": "stop"},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_cancel.status_code == 200
    assert r_cancel.json()["status"] == "cancelled"

    # Lock conflict (SQLSTATE 55P03) maps to HTTP 409
    class _LockTimeoutOrig(Exception):
        sqlstate = "55P03"

    mock_svc = AsyncMock()
    mock_svc.pause_run.side_effect = OperationalError(
        "SELECT", {}, _LockTimeoutOrig("lock_timeout")
    )
    from icpe.api.deps import get_workflow_service

    app.dependency_overrides[get_workflow_service] = lambda: mock_svc
    r_lock = await api_client.post(
        "/api/v1/workflow-runs/wfr_1/pause",
        json={"expected_version": 4},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_lock.status_code == 409
    assert r_lock.json()["code"] == "lock_conflict"


@pytest.mark.asyncio
async def test_legacy_domain_decide_ignores_workflow_sync_and_wakeup_when_flag_disabled(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _seed_workflow_fixtures(db_session, with_second_approval=False)
    db_session.add(
        ContentBrief(
            id="brf_standalone_off",
            tenant_id="ten_a",
            project_id="proj_1",
            site_id="site_1",
            version=2,
            status="pending_approval",
            brief_json=_VALID_BRIEF_JSON,
        )
    )
    await db_session.commit()

    _install_role_headers(api_client, workflows_enabled=False)
    app = api_client._transport.app  # type: ignore[attr-defined]
    spy = _SpyWakeupBus()
    app.dependency_overrides[get_workflow_wakeup_bus] = lambda: spy

    # 1. Correlated legacy brief /decide succeeds on domain but does NOT touch workflow or wakeup
    r_corr = await api_client.post(
        "/api/v1/projects/proj_1/briefs/brf_1/decide",
        json={"decision": "approved", "note": "flag off"},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_corr.status_code == 200
    assert r_corr.json()["status"] == "approved"
    assert spy.calls == []

    # 2. Standalone legacy brief /decide also succeeds with flag disabled
    r_stand = await api_client.post(
        "/api/v1/projects/proj_1/briefs/brf_standalone_off/decide",
        json={"decision": "approved", "note": "standalone flag off"},
        headers={"X-Tenant-Id": "ten_a", "X-Role": "editor"},
    )
    assert r_stand.status_code == 200
    assert r_stand.json()["status"] == "approved"
    assert spy.calls == []

    # Verify workflow run, approval, and step remain untouched in DB
    db_session.expire_all()
    run = (
        await db_session.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_1"))
    ).scalar_one()
    wfa = (
        await db_session.execute(
            select(WorkflowApprovalRequest).where(WorkflowApprovalRequest.id == "wfa_wfr_1_1")
        )
    ).scalar_one()
    step = (
        await db_session.execute(select(WorkflowStepRun).where(WorkflowStepRun.id == "wfs_wfr_1_1"))
    ).scalar_one()
    assert run.status == "waiting_approval"
    assert run.version == 1
    assert wfa.status == "pending"
    assert step.status == "waiting_approval"
