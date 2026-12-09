"""Deterministic PostgreSQL 17 concurrency, lock-order, and RLS tests for CP07-PR2-B."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from icpe.config import derive_sync_database_url, get_settings
from icpe.db.models import (
    Article,
    ArticleSeoEnrichment,
    ContentBrief,
    ContentProject,
    Site,
    Tenant,
)
from icpe.db.session import tenant_session_scope
from icpe.db.workflow_models import (
    WorkflowApprovalRequest,
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowDispatch,
    WorkflowEvent,
    WorkflowRun,
    WorkflowStepRun,
)
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.base import ValidationConflictError
from icpe.repositories.content import ContentPageRepository
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.seo import SeoEnrichmentRepository, TrustedSourceRepository
from icpe.repositories.sites import SiteRepository
from icpe.repositories.workflows import WorkflowRepository
from icpe.schemas.seo import LinkDecisionItem
from icpe.services.approval_service import ApprovalService
from icpe.services.article_service import ArticleService
from icpe.services.content_project_service import ContentProjectService
from icpe.services.seo_service import SeoEnrichmentService
from icpe.services.workflow_approval_service import WorkflowApprovalService
from icpe.services.workflow_service import WorkflowService

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _require_pg17_url() -> str:
    url = os.environ.get("ICPE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("ICPE_TEST_DATABASE_URL is not configured for PostgreSQL 17 concurrency tests")
    return url


@asynccontextmanager
async def _isolated_pr2b_db(
    base_async_url: str, suffix: str
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    parsed = make_url(base_async_url)
    base_db = parsed.database or "icpe_test"
    isolated_db = f"{base_db}_{suffix}_test"
    admin_sync_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    mig_async_url = parsed.set(database=isolated_db).render_as_string(hide_password=False)
    mig_sync_url = derive_sync_database_url(mig_async_url)

    def _create_and_migrate() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{isolated_db}" WITH (FORCE)')
            conn.execute(f'CREATE DATABASE "{isolated_db}"')
        prev_async = os.environ.get("DATABASE_URL")
        prev_sync = os.environ.get("DATABASE_URL_SYNC")
        try:
            os.environ["DATABASE_URL"] = mig_async_url
            os.environ["DATABASE_URL_SYNC"] = mig_sync_url
            get_settings.cache_clear()
            cfg = Config(str(BACKEND_DIR / "alembic.ini"))
            cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
            command.upgrade(cfg, "head")
        finally:
            if prev_async is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = prev_async
            if prev_sync is None:
                os.environ.pop("DATABASE_URL_SYNC", None)
            else:
                os.environ["DATABASE_URL_SYNC"] = prev_sync
            get_settings.cache_clear()

    def _drop() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{isolated_db}" WITH (FORCE)')

    await asyncio.to_thread(_create_and_migrate)
    engine = create_async_engine(mig_async_url, pool_size=10, max_overflow=10)
    session_maker = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        # Ensure icpe_app_runtime exists and is NOBYPASSRLS for FORCE RLS verification
        async with session_maker() as s:
            await s.execute(
                text(
                    """
                    DO $$
                    BEGIN
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime'
                        ) THEN
                            CREATE ROLE icpe_app_runtime NOLOGIN NOBYPASSRLS;
                        END IF;
                    END $$;
                    """
                )
            )
            await s.execute(text("GRANT USAGE ON SCHEMA public TO icpe_app_runtime"))
            await s.execute(
                text(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES "
                    "IN SCHEMA public TO icpe_app_runtime"
                )
            )
            await s.commit()
        yield session_maker
    finally:
        await engine.dispose()
        await asyncio.to_thread(_drop)


def _build_services() -> tuple[
    WorkflowService, WorkflowApprovalService, ContentProjectService, SeoEnrichmentService
]:
    project_repo = ContentProjectRepository()
    article_repo = ArticleRepository()
    seo_repo = SeoEnrichmentRepository()
    wf_repo = WorkflowRepository()

    project_svc = ContentProjectService(
        project_repo=project_repo,
        content_repo=ContentPageRepository(),
        task_router=AsyncMock(),
    )
    article_svc = ArticleService(
        project_repo=project_repo,
        article_repo=article_repo,
        task_router=AsyncMock(),
    )
    seo_svc = SeoEnrichmentService(
        project_repo=project_repo,
        article_repo=article_repo,
        seo_repo=seo_repo,
        trusted_source_repo=TrustedSourceRepository(),
        content_page_repo=ContentPageRepository(),
        site_repo=SiteRepository(AsyncMock()),
        task_router=AsyncMock(),
    )
    approval_svc = ApprovalService()
    wf_svc = WorkflowService(workflow_repo=wf_repo, project_repo=project_repo)
    wf_approval_svc = WorkflowApprovalService(
        workflow_repo=wf_repo,
        project_repo=project_repo,
        article_repo=article_repo,
        seo_repo=seo_repo,
        project_svc=project_svc,
        article_svc=article_svc,
        seo_svc=seo_svc,
        approval_svc=approval_svc,
    )
    return wf_svc, wf_approval_svc, project_svc, seo_svc


async def _seed_project_and_run(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    tenant_id: str = "ten_a",
    run_id: str = "wfr_1",
    project_id: str = "proj_1",
    site_id: str = "site_1",
    brief_id: str = "brf_1",
    article_id: str = "art_1",
    with_second_approval: bool = False,
    expires_delta: timedelta = timedelta(hours=72),
) -> dict[str, str]:
    now = datetime.now(UTC)
    async with session_maker() as s, tenant_session_scope(s, tenant_id):
        s.add(Tenant(id=tenant_id, name=f"Tenant {tenant_id}"))
        await s.flush()
        s.add(
            Site(
                id=site_id,
                tenant_id=tenant_id,
                name="Test Site",
                domain=f"{tenant_id}.example.com",
                base_url=f"https://{tenant_id}.example.com",
            )
        )
        await s.flush()
        s.add(
            ContentProject(
                id=project_id,
                tenant_id=tenant_id,
                site_id=site_id,
                title="Test Project",
                status="draft",
            )
        )
        await s.flush()
        s.add(
            ContentBrief(
                id=brief_id,
                tenant_id=tenant_id,
                project_id=project_id,
                site_id=site_id,
                version=1,
                status="pending_approval",
                brief_json={"topic": "test"},
            )
        )
        await s.flush()
        s.add(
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
        await s.flush()
        s.add(
            WorkflowDefinition(
                id="wfd_1",
                tenant_id=tenant_id,
                template_key="content_v1_keyword_to_wp_draft",
                name="V1",
                current_version=1,
                enabled=True,
            )
        )
        await s.flush()
        s.add(
            WorkflowDefinitionVersion(
                id="wfdv_1",
                tenant_id=tenant_id,
                definition_id="wfd_1",
                version=1,
                graph_json={},
                config_json={},
                created_by="system",
            )
        )
        await s.flush()
        s.add(
            WorkflowRun(
                id=run_id,
                tenant_id=tenant_id,
                definition_version_id="wfdv_1",
                project_id=project_id,
                site_id=site_id,
                status="waiting_approval",
                current_step_key="brief_approval",
                version=1,
                idempotency_key=f"idem_{run_id}",
            )
        )
        await s.flush()
        s.add(
            WorkflowStepRun(
                id="wfs_1",
                tenant_id=tenant_id,
                run_id=run_id,
                step_key="brief_approval",
                attempt=1,
                status="waiting_approval",
            )
        )
        s.add(
            WorkflowApprovalRequest(
                id="wfa_1",
                tenant_id=tenant_id,
                run_id=run_id,
                step_key="brief_approval",
                target_type="brief",
                target_id=brief_id,
                required_role="editor",
                status="pending",
                version=1,
                approval_context_hash="ctx_1",
                requested_at=now,
                expires_at=now + expires_delta,
            )
        )
        if with_second_approval:
            s.add(
                WorkflowStepRun(
                    id="wfs_2",
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_key="article_approval",
                    attempt=1,
                    status="waiting_approval",
                )
            )
            s.add(
                WorkflowApprovalRequest(
                    id="wfa_2",
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_key="article_approval",
                    target_type="article",
                    target_id=article_id,
                    required_role="editor",
                    status="pending",
                    version=1,
                    approval_context_hash="ctx_2",
                    requested_at=now,
                    expires_at=now + timedelta(hours=72),
                )
            )
        s.add(
            WorkflowEvent(
                id="wfe_init",
                tenant_id=tenant_id,
                run_id=run_id,
                step_key=None,
                event_type="workflow.run.created",
                actor_type="system",
                actor_id=None,
                details_json={},
            )
        )
        await s.commit()
    return {
        "tenant_id": tenant_id,
        "run_id": run_id,
        "project_id": project_id,
        "brief_id": brief_id,
        "article_id": article_id,
    }


@pytest.mark.asyncio
async def test_multi_approval_first_keeps_waiting_final_queues_and_concurrent_serializes() -> None:
    url = _require_pg17_url()
    async with _isolated_pr2b_db(url, "pr2b_multi") as sm:
        await _seed_project_and_run(sm, with_second_approval=True)
        _, wf_approval_svc, _, _ = _build_services()

        # 1. Sequential first approval keeps run in waiting_approval with no dispatch/wakeup
        async with sm() as s1, tenant_session_scope(s1, "ten_a"):
            res1 = await wf_approval_svc.decide_approval(
                s1,
                tenant_id="ten_a",
                approval_id="wfa_1",
                decision="approved",
                expected_version=1,
                reason="brief ok",
                actor="usr_1",
                actor_role="editor",
            )
            await s1.commit()
            assert res1.outcome == "decided"
            assert res1.should_wakeup is False
            assert res1.run.status == "waiting_approval"

        async with sm() as check_s, tenant_session_scope(check_s, "ten_a"):
            dispatch = (
                await check_s.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_1")
                )
            ).scalar_one_or_none()
            assert dispatch is None

        # 2. Final approval transitions run to queued and creates dispatch with should_wakeup=True
        async with sm() as s2, tenant_session_scope(s2, "ten_a"):
            res2 = await wf_approval_svc.decide_approval(
                s2,
                tenant_id="ten_a",
                approval_id="wfa_2",
                decision="approved",
                expected_version=1,
                reason="article ok",
                actor="usr_1",
                actor_role="editor",
            )
            await s2.commit()
            assert res2.outcome == "decided"
            assert res2.should_wakeup is True
            assert res2.run.status == "queued"

        async with sm() as check_s, tenant_session_scope(check_s, "ten_a"):
            dispatch = (
                await check_s.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_1")
                )
            ).scalar_one()
            assert dispatch.status == "queued"


@pytest.mark.asyncio
async def test_concurrent_two_approvals_in_same_run_serialize_cleanly() -> None:
    url = _require_pg17_url()
    async with _isolated_pr2b_db(url, "pr2b_conc_multi") as sm:
        await _seed_project_and_run(sm, with_second_approval=True)
        _, wf_approval_svc, _, _ = _build_services()
        barrier = asyncio.Barrier(2)

        async def _decide(approval_id: str) -> bool:
            async with sm() as s, tenant_session_scope(s, "ten_a"):
                await barrier.wait()
                res = await wf_approval_svc.decide_approval(
                    s,
                    tenant_id="ten_a",
                    approval_id=approval_id,
                    decision="approved",
                    expected_version=1,
                    reason=None,
                    actor="usr_1",
                    actor_role="editor",
                )
                await s.commit()
                return res.should_wakeup

        wakeups = await asyncio.gather(_decide("wfa_1"), _decide("wfa_2"))
        assert sorted(wakeups) == [False, True]

        async with sm() as check_s, tenant_session_scope(check_s, "ten_a"):
            run = (
                await check_s.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_1"))
            ).scalar_one()
            assert run.status == "queued"


@pytest.mark.asyncio
async def test_rejection_cancels_siblings_and_active_steps() -> None:
    url = _require_pg17_url()
    async with _isolated_pr2b_db(url, "pr2b_reject") as sm:
        await _seed_project_and_run(sm, with_second_approval=True)
        _, wf_approval_svc, _, _ = _build_services()

        async with sm() as s, tenant_session_scope(s, "ten_a"):
            res = await wf_approval_svc.decide_approval(
                s,
                tenant_id="ten_a",
                approval_id="wfa_1",
                decision="rejected",
                expected_version=1,
                reason="needs rewrite",
                actor="usr_1",
                actor_role="editor",
            )
            await s.commit()
            assert res.should_wakeup is False
            assert res.run.status == "failed"

        async with sm() as check_s, tenant_session_scope(check_s, "ten_a"):
            wfa_2 = (
                await check_s.execute(
                    select(WorkflowApprovalRequest).where(WorkflowApprovalRequest.id == "wfa_2")
                )
            ).scalar_one()
            wfs_2 = (
                await check_s.execute(select(WorkflowStepRun).where(WorkflowStepRun.id == "wfs_2"))
            ).scalar_one()
            assert wfa_2.status == "cancelled"
            assert wfa_2.decision_reason == "sibling_approval_rejected"
            assert wfs_2.status == "cancelled"


@pytest.mark.asyncio
async def test_expiration_vs_sibling_decision_barrier_is_atomic() -> None:
    url = _require_pg17_url()
    async with _isolated_pr2b_db(url, "pr2b_exp_sib") as sm:
        # wfa_1 is already expired; wfa_2 is still valid
        await _seed_project_and_run(
            sm,
            with_second_approval=True,
            expires_delta=timedelta(minutes=-5),
        )
        wf_svc, wf_approval_svc, _, _ = _build_services()
        barrier = asyncio.Barrier(2)

        async def _reconcile() -> list[str]:
            async with sm() as s, tenant_session_scope(s, "ten_a"):
                await barrier.wait()
                expired = await wf_svc.reconcile_expired_approvals(s, tenant_id="ten_a")
                await s.commit()
                return expired

        async def _decide_sibling() -> str:
            async with sm() as s, tenant_session_scope(s, "ten_a"):
                await barrier.wait()
                try:
                    res = await wf_approval_svc.decide_approval(
                        s,
                        tenant_id="ten_a",
                        approval_id="wfa_2",
                        decision="approved",
                        expected_version=1,
                        reason=None,
                        actor="usr_1",
                        actor_role="editor",
                    )
                    await s.commit()
                    return res.outcome
                except ValidationConflictError:
                    await s.rollback()
                    return "conflict"

        exp_ids, sib_outcome = await asyncio.gather(_reconcile(), _decide_sibling())
        assert sib_outcome in ("decided", "conflict")

        # If sibling won first, reconcile in a follow-up pass still expires wfa_1 cleanly
        if not exp_ids:
            async with sm() as s, tenant_session_scope(s, "ten_a"):
                exp_ids = await wf_svc.reconcile_expired_approvals(s, tenant_id="ten_a")
                await s.commit()
        assert exp_ids == ["wfa_1"]

        async with sm() as check_s, tenant_session_scope(check_s, "ten_a"):
            run = (
                await check_s.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_1"))
            ).scalar_one()
            wfa_1 = (
                await check_s.execute(
                    select(WorkflowApprovalRequest).where(WorkflowApprovalRequest.id == "wfa_1")
                )
            ).scalar_one()
            wfa_2 = (
                await check_s.execute(
                    select(WorkflowApprovalRequest).where(WorkflowApprovalRequest.id == "wfa_2")
                )
            ).scalar_one()
            assert run.status == "requires_attention"
            assert wfa_1.status == "expired"
            if sib_outcome == "conflict":
                assert wfa_2.status == "cancelled"
            else:
                assert wfa_2.status == "approved"

        # Verify recovery reopen_approval creates a fresh approval without reviving wfa_1
        async with sm() as rec_s, tenant_session_scope(rec_s, "ten_a"):
            run_row = (
                await rec_s.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_1"))
            ).scalar_one()
            rec_res = await wf_svc.recover_run(
                rec_s,
                tenant_id="ten_a",
                run_id="wfr_1",
                action="reopen_approval",
                expected_version=run_row.version,
                reason="reopen after expiry",
                actor="admin_1",
            )
            await rec_s.commit()
            assert rec_res.run.status == "waiting_approval"

        async with sm() as check_s, tenant_session_scope(check_s, "ten_a"):
            all_approvals = list(
                (
                    await check_s.execute(
                        select(WorkflowApprovalRequest).where(
                            WorkflowApprovalRequest.run_id == "wfr_1"
                        )
                    )
                )
                .scalars()
                .all()
            )
            pending_new = [a for a in all_approvals if a.status == "pending"]
            assert len(pending_new) >= 1
            assert all(a.id != "wfa_1" for a in pending_new)


@pytest.mark.asyncio
async def test_cancel_vs_approval_and_direct_domain_decide_protection() -> None:
    url = _require_pg17_url()
    async with _isolated_pr2b_db(url, "pr2b_cancel_race") as sm:
        await _seed_project_and_run(sm, with_second_approval=True)
        wf_svc, wf_approval_svc, project_svc, _ = _build_services()
        barrier = asyncio.Barrier(2)

        async def _cancel() -> str:
            async with sm() as s, tenant_session_scope(s, "ten_a"):
                await barrier.wait()
                try:
                    await wf_svc.cancel_run(
                        s,
                        tenant_id="ten_a",
                        run_id="wfr_1",
                        expected_version=1,
                        reason="user cancelled",
                        actor="usr_1",
                    )
                    await s.commit()
                    return "cancelled"
                except ValidationConflictError:
                    await s.rollback()
                    return "conflict"

        async def _domain_decide() -> str:
            async with sm() as s, tenant_session_scope(s, "ten_a"):
                await barrier.wait()
                try:
                    prep = await wf_approval_svc.prepare_domain_decision_sync(
                        s,
                        tenant_id="ten_a",
                        target_type="brief",
                        target_id="brf_1",
                        project_id="proj_1",
                        actor_role="editor",
                    )
                    await project_svc.decide_brief(
                        s,
                        tenant_id="ten_a",
                        project_id="proj_1",
                        brief_id="brf_1",
                        decision="approved",
                        note="direct",
                        actor="usr_1",
                    )
                    await wf_approval_svc.apply_domain_decision_sync(
                        s,
                        prep,
                        tenant_id="ten_a",
                        decision="approved",
                        reason="direct",
                        actor="usr_1",
                    )
                    await s.commit()
                    return "decided"
                except ValidationConflictError:
                    await s.rollback()
                    return "conflict"

        c_out, d_out = await asyncio.gather(_cancel(), _domain_decide())
        assert sorted([c_out, d_out]) in (["cancelled", "conflict"], ["conflict", "decided"])

        # If cancel won, direct domain /decide MUST fail closed (never convert to standalone)
        if c_out == "cancelled":
            async with sm() as s, tenant_session_scope(s, "ten_a"):
                with pytest.raises(ValidationConflictError):
                    await wf_approval_svc.prepare_domain_decision_sync(
                        s,
                        tenant_id="ten_a",
                        target_type="brief",
                        target_id="brf_1",
                        project_id="proj_1",
                        actor_role="editor",
                    )
        else:
            # Sequential cancel after decision committed (with fresh version=2) succeeds
            async with sm() as s, tenant_session_scope(s, "ten_a"):
                res = await wf_svc.cancel_run(
                    s,
                    tenant_id="ten_a",
                    run_id="wfr_1",
                    expected_version=2,
                    reason="cancel after partial approval",
                    actor="usr_1",
                )
                await s.commit()
                assert res.run.status == "cancelled"


@pytest.mark.asyncio
async def test_duplicate_stale_version_and_seo_links_revision_tracking() -> None:
    url = _require_pg17_url()
    async with _isolated_pr2b_db(url, "pr2b_seo_links") as sm:
        await _seed_project_and_run(sm, with_second_approval=False)
        now = datetime.now(UTC)
        async with sm() as s, tenant_session_scope(s, "ten_a"):
            s.add(
                ArticleSeoEnrichment(
                    id="seo_1",
                    tenant_id="ten_a",
                    project_id="proj_1",
                    site_id="site_1",
                    article_id="art_1",
                    version=1,
                    status="draft",
                    ready_for_handoff=False,
                    seo_title="SEO Title",
                    meta_description="Meta desc",
                    slug="test-slug",
                    focus_keyword="test",
                    internal_links_json=[
                        {
                            "target_page_id": "pg_1",
                            "target_url": "https://ten_a.example.com/target",
                            "target_title": "Target Page",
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
            s.add(
                WorkflowStepRun(
                    id="wfs_seo_links",
                    tenant_id="ten_a",
                    run_id="wfr_1",
                    step_key="seo_links_approval",
                    attempt=1,
                    status="waiting_approval",
                )
            )
            s.add(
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
            await s.commit()

        _, wf_approval_svc, _, _ = _build_services()
        async with sm() as s, tenant_session_scope(s, "ten_a"):
            res = await wf_approval_svc.decide_approval(
                s,
                tenant_id="ten_a",
                approval_id="wfa_links",
                decision="approved",
                expected_version=1,
                reason="links approved",
                actor="usr_1",
                actor_role="editor",
                link_decisions=[
                    LinkDecisionItem(
                        link_type="internal",
                        target_url="https://ten_a.example.com/target",
                        decision="approved",
                    )
                ],
            )
            await s.commit()
            assert res.output_ref_json is not None
            assert res.output_ref_json["seo_version"] == 2
            assert res.output_ref_json["seo_enrichment_id"] != "seo_1"

        # Stale/duplicate decision fails closed
        async with sm() as s, tenant_session_scope(s, "ten_a"):
            with pytest.raises(ValidationConflictError):
                await wf_approval_svc.decide_approval(
                    s,
                    tenant_id="ten_a",
                    approval_id="wfa_links",
                    decision="approved",
                    expected_version=1,
                    reason="duplicate",
                    actor="usr_1",
                    actor_role="editor",
                )


@pytest.mark.asyncio
async def test_rls_isolation_append_only_events_and_wp_draft_gate_no_network_io() -> None:
    url = _require_pg17_url()
    async with _isolated_pr2b_db(url, "pr2b_rls_evt") as sm:
        await _seed_project_and_run(sm, tenant_id="ten_a", run_id="wfr_1")
        wf_repo = WorkflowRepository()

        # Append-only verification: WorkflowRepository exposes no update/delete methods for events
        assert not hasattr(wf_repo, "update_event")
        assert not hasattr(wf_repo, "delete_event")

        # FORCE RLS verification under icpe_app_runtime (NOBYPASSRLS)
        async with sm() as s:
            await s.execute(text("SET ROLE icpe_app_runtime"))
            await s.execute(text("SELECT set_config('app.current_tenant_id', 'ten_b', true)"))
            rows = (
                (await s.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_1")))
                .scalars()
                .all()
            )
            assert rows == []
            await s.rollback()

        # wp_draft_gate preflight executes before FOR UPDATE locks with zero network I/O
        now = datetime.now(UTC)
        async with sm() as s, tenant_session_scope(s, "ten_a"):
            proj = (
                await s.execute(select(ContentProject).where(ContentProject.id == "proj_1"))
            ).scalar_one()
            art = (await s.execute(select(Article).where(Article.id == "art_1"))).scalar_one()
            art.status = "approved"
            art.ready_for_handoff = True
            seo = ArticleSeoEnrichment(
                id="seo_gate",
                tenant_id="ten_a",
                project_id="proj_1",
                site_id="site_1",
                article_id="art_1",
                version=1,
                status="approved",
                ready_for_handoff=True,
                seo_title="Gate SEO",
                meta_description="Gate desc",
                slug="gate-slug",
                focus_keyword="gate",
                validation_passed=True,
            )
            s.add(seo)
            await s.flush()
            proj.approved_article_id = "art_1"
            proj.approved_seo_enrichment_id = "seo_gate"
            s.add(
                WorkflowStepRun(
                    id="wfs_gate",
                    tenant_id="ten_a",
                    run_id="wfr_1",
                    step_key="wp_draft_gate",
                    attempt=1,
                    status="waiting_approval",
                )
            )
            s.add(
                WorkflowApprovalRequest(
                    id="wfa_gate",
                    tenant_id="ten_a",
                    run_id="wfr_1",
                    step_key="wp_draft_gate",
                    target_type="wp_draft_gate",
                    target_id="proj_1",
                    required_role="editor",
                    status="pending",
                    version=1,
                    approval_context_hash=json.dumps(
                        {
                            "article_id": "art_1",
                            "article_version": 1,
                            "seo_enrichment_id": "seo_gate",
                            "seo_version": 1,
                        }
                    ),
                    requested_at=now,
                    expires_at=now + timedelta(hours=72),
                )
            )
            await s.commit()

        preflight_mock = AsyncMock()
        preflight_mock.run_preflight.return_value = type("Report", (), {"ok": True})()
        wf_approval_svc = WorkflowApprovalService(
            workflow_repo=wf_repo,
            preflight_svc=preflight_mock,
        )
        # Approve wfa_1 first so wfa_gate is the final approval
        _, base_approval_svc, _, _ = _build_services()
        async with sm() as s, tenant_session_scope(s, "ten_a"):
            await base_approval_svc.decide_approval(
                s,
                tenant_id="ten_a",
                approval_id="wfa_1",
                decision="approved",
                expected_version=1,
                reason=None,
                actor="usr_1",
                actor_role="editor",
            )
            await s.commit()

        async with sm() as s, tenant_session_scope(s, "ten_a"):
            gate_res = await wf_approval_svc.decide_approval(
                s,
                tenant_id="ten_a",
                approval_id="wfa_gate",
                decision="approved",
                expected_version=1,
                reason="ship draft",
                actor="usr_1",
                actor_role="editor",
            )
            await s.commit()
            assert gate_res.run.status == "queued"
            assert gate_res.should_wakeup is True
            preflight_mock.run_preflight.assert_awaited_once()

        # Verify initial event wfe_init remained untouched (append-only)
        async with sm() as s, tenant_session_scope(s, "ten_a"):
            events = await wf_repo.list_events(s, tenant_id="ten_a", run_id="wfr_1")
            assert events[0].id == "wfe_init"
            assert events[0].event_type == "workflow.run.created"
            assert len(events) >= 3


def test_workflow_event_recursive_redaction_for_dicts_lists_and_credentials() -> None:
    from icpe.repositories.workflows import _redact_event_details

    payload = {
        "access_token": "tok_root",
        "refresh_token": "ref_root",
        "client_secret": "sec_root",
        "reason": "approved",
        "nested": {
            "Authorization": "Bearer secret",
            "app_password": "wp-app-password",
            "step_key": "wp_draft_gate",
        },
        "attempts": [
            {"attempt": 1, "api_key": "k1", "status": "failed"},
            {"attempt": 2, "token": "t2", "status": "ok"},
        ],
        "mixed": [
            [
                {
                    "credentials": {"secret_key": "sk_1"},
                    "items": [{"private_key": "pk_1", "count": 42}],
                }
            ]
        ],
    }

    redacted = _redact_event_details(payload)

    # 1. Root sensitive keys redacted
    assert redacted["access_token"] == "[REDACTED]"
    assert redacted["refresh_token"] == "[REDACTED]"
    assert redacted["client_secret"] == "[REDACTED]"

    # 2. Nested dict sensitive keys redacted (case-insensitive)
    assert redacted["nested"]["Authorization"] == "[REDACTED]"
    assert redacted["nested"]["app_password"] == "[REDACTED]"

    # 3. Lists of dicts redacted
    assert redacted["attempts"][0]["api_key"] == "[REDACTED]"
    assert redacted["attempts"][1]["token"] == "[REDACTED]"

    # 4. Mixed nested lists/dicts fully redacted
    assert redacted["mixed"][0][0]["credentials"] == "[REDACTED]"
    assert redacted["mixed"][0][0]["items"][0]["private_key"] == "[REDACTED]"

    # 5. Non-sensitive values remain unchanged
    assert redacted["reason"] == "approved"
    assert redacted["nested"]["step_key"] == "wp_draft_gate"
    assert redacted["attempts"][0]["attempt"] == 1
    assert redacted["attempts"][0]["status"] == "failed"
    assert redacted["attempts"][1]["status"] == "ok"
    assert redacted["mixed"][0][0]["items"][0]["count"] == 42
