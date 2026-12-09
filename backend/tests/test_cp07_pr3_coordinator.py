"""CP07-PR3 tests: LangGraph checkpointer, V1 graph, fencing, crash recovery, and WorkerRunner."""

from __future__ import annotations

import asyncio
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
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import Checkpoint, CheckpointMetadata
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from icpe.cli.worker import WORKER_NAMES as CLI_WORKER_NAMES
from icpe.config import Settings, derive_sync_database_url, get_settings
from icpe.db.models import (
    Article,
    ArticleSeoEnrichment,
    ContentBrief,
    ContentProject,
    ContentProjectKeyword,
    Keyword,
    KeywordSource,
    Site,
    Tenant,
)
from icpe.db.session import open_tenant_session
from icpe.db.workflow_models import (
    WorkflowApprovalRequest,
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowDispatch,
    WorkflowRun,
    WorkflowStepRun,
)
from icpe.db.wp_models import WordPressSyncJob
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.seo import SeoEnrichmentRepository
from icpe.repositories.workflows import WorkflowRepository
from icpe.services.workflow_approval_service import WorkflowApprovalService
from icpe.services.wp_preflight_service import WordPressPreflightReport
from icpe.workers.runner import WORKER_NAMES as RUNNER_WORKER_NAMES
from icpe.workers.runner import WorkerRunner
from icpe.workers.workflow_coordinator import WorkflowCoordinatorWorker
from icpe.workflows.checkpointer import MAX_CHECKPOINT_BYTES, TenantPostgresCheckpointSaver
from icpe.workflows.v1_graph import V1GraphDeps

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _require_pg17_url() -> str:
    url = os.environ.get("ICPE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("ICPE_TEST_DATABASE_URL is not configured for PostgreSQL 17 PR3 tests")
    return url


@asynccontextmanager
async def _isolated_pr3_db(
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
        yield session_maker
    finally:
        await engine.dispose()
        await asyncio.to_thread(_drop)


async def _seed_v1_run(
    sm: async_sessionmaker[AsyncSession],
    *,
    tenant_id: str = "ten_a",
    run_id: str = "wfr_1",
    approved_all: bool = False,
) -> None:
    now = datetime.now(UTC)
    async with open_tenant_session(tenant_id, session_factory=sm) as db:
        db.add(Tenant(id=tenant_id, name=f"Tenant {tenant_id}"))
        await db.flush()
        db.add(
            Site(
                id="site_1",
                tenant_id=tenant_id,
                name="Site",
                domain="ten-a.example.com",
                base_url="https://ten-a.example.com",
            )
        )
        await db.flush()
        db.add(
            KeywordSource(
                id="kws_1",
                tenant_id=tenant_id,
                site_id="site_1",
                provider="gsc",
                label="GSC",
            )
        )
        await db.flush()
        db.add(
            Keyword(
                id="kw_1",
                tenant_id=tenant_id,
                site_id="site_1",
                source_id="kws_1",
                display_keyword="seo guide",
                normalized_keyword="seo guide",
            )
        )
        await db.flush()
        db.add(
            ContentProject(
                id="proj_1",
                tenant_id=tenant_id,
                site_id="site_1",
                title="SEO Guide Project",
                status="approved" if approved_all else "draft",
            )
        )
        await db.flush()
        db.add(
            ContentProjectKeyword(
                id="cpk_1",
                tenant_id=tenant_id,
                project_id="proj_1",
                site_id="site_1",
                keyword_id="kw_1",
                role="primary",
            )
        )
        db.add(
            ContentBrief(
                id="brf_1",
                tenant_id=tenant_id,
                project_id="proj_1",
                site_id="site_1",
                version=1,
                status="approved" if approved_all else "pending_approval",
                eligible_for_production=approved_all,
                brief_json={"topic": "seo"},
            )
        )
        await db.flush()
        db.add(
            Article(
                id="art_1",
                tenant_id=tenant_id,
                project_id="proj_1",
                site_id="site_1",
                brief_id="brf_1",
                version=1,
                status="approved" if approved_all else "pending_approval",
                ready_for_handoff=approved_all,
                title="SEO Guide",
                blocks_json=[],
                serialized_html="<p>SEO</p>",
                word_count=1,
            )
        )
        await db.flush()
        db.add(
            ArticleSeoEnrichment(
                id="seo_1",
                tenant_id=tenant_id,
                project_id="proj_1",
                site_id="site_1",
                article_id="art_1",
                version=1,
                status="approved" if approved_all else "pending_approval",
                ready_for_handoff=approved_all,
                seo_title="SEO Title",
                meta_description="Meta",
                slug="seo-guide",
                focus_keyword="seo guide",
                validation_passed=True,
            )
        )
        await db.flush()
        if approved_all:
            proj = (
                await db.execute(select(ContentProject).where(ContentProject.id == "proj_1"))
            ).scalar_one()
            proj.approved_brief_id = "brf_1"
            proj.approved_article_id = "art_1"
            proj.approved_seo_enrichment_id = "seo_1"
        db.add(
            WorkflowDefinition(
                id="wfd_1",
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
                id="wfdv_1",
                tenant_id=tenant_id,
                definition_id="wfd_1",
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
                definition_version_id="wfdv_1",
                project_id="proj_1",
                site_id="site_1",
                status="queued",
                version=1,
                idempotency_key=f"idem_{run_id}",
            )
        )
        await db.flush()
        db.add(
            WorkflowDispatch(
                run_id=run_id,
                tenant_id=tenant_id,
                status="queued",
                available_at=now - timedelta(seconds=1),
            )
        )
        if approved_all:
            db.add(
                WorkflowApprovalRequest(
                    id="wfa_gate_ok",
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_key="wp_draft_gate",
                    target_type="wp_draft_gate",
                    target_id="proj_1",
                    required_role="editor",
                    status="approved",
                    version=2,
                    approval_context_hash="{}",
                    requested_at=now,
                    expires_at=now + timedelta(hours=72),
                )
            )
        await db.commit()


def _enabled_settings() -> Settings:
    return Settings(
        icpe_env="test",
        database_url="postgresql+asyncpg://icpe:icpe@localhost:5432/icpe_test",
        database_url_sync="postgresql+psycopg://icpe:icpe@localhost:5432/icpe_test",
        cp07_workflows_enabled=True,
        cp07_n8n_enabled=False,
    )


def test_worker_runner_and_cli_register_workflow_coordinator() -> None:
    assert "workflow-coordinator" in CLI_WORKER_NAMES
    assert "workflow-coordinator" in RUNNER_WORKER_NAMES
    runner = WorkerRunner(
        worker_name="workflow-coordinator",
        settings=_enabled_settings(),
        health_port=None,
    )
    built = runner._build_workers()
    assert [name for name, _, _ in built] == ["workflow-coordinator"]


@pytest.mark.asyncio
async def test_checkpointer_pg17_rls_payload_limits_and_thread_isolation() -> None:
    url = _require_pg17_url()
    async with _isolated_pr3_db(url, "pr3_ckpt") as sm:
        await _seed_v1_run(sm)
        saver = TenantPostgresCheckpointSaver(session_factory=sm, tenant_id="ten_a", run_id="wfr_1")
        cfg: RunnableConfig = {"configurable": {"thread_id": "ten_a:wfr_1", "checkpoint_ns": ""}}

        # 1. Cross-tenant / cross-run thread_id rejected before DB access
        with pytest.raises(PermissionError):
            await saver.aget_tuple({"configurable": {"thread_id": "ten_b:wfr_1"}})
        with pytest.raises(PermissionError):
            await saver.aget_tuple({"configurable": {"thread_id": "ten_a:wfr_other"}})

        # 2. Sensitive keys rejected (including nested inside lists)
        bad_ckpt = Checkpoint(
            v=1,
            id="ckpt_bad",
            ts=datetime.now(UTC).isoformat(),
            channel_values={"items": [{"access_token": "secret_tok"}]},
            channel_versions={},
            versions_seen={},
            updated_channels=[],
        )
        with pytest.raises(ValueError, match="Forbidden sensitive key"):
            await saver.aput(cfg, bad_ckpt, CheckpointMetadata(), {})

        # 3. > 64KB payload rejected
        huge_ckpt = Checkpoint(
            v=1,
            id="ckpt_huge",
            ts=datetime.now(UTC).isoformat(),
            channel_values={"blob": "x" * (MAX_CHECKPOINT_BYTES + 100)},
            channel_versions={},
            versions_seen={},
            updated_channels=[],
        )
        with pytest.raises(ValueError, match="exceeds"):
            await saver.aput(cfg, huge_ckpt, CheckpointMetadata(), {})

        # 4. Valid checkpoint + writes round-trip
        ok_ckpt = Checkpoint(
            v=1,
            id="ckpt_1",
            ts=datetime.now(UTC).isoformat(),
            channel_values={"project_id": "proj_1", "step": "brief"},
            channel_versions={"project_id": 1},
            versions_seen={},
            updated_channels=["project_id"],
        )
        saved_cfg = await saver.aput(cfg, ok_ckpt, CheckpointMetadata(step=1), {})
        await saver.aput_writes(saved_cfg, [("step", "brief")], task_id="task_1")

        loaded = await saver.aget_tuple(saved_cfg)
        assert loaded is not None
        assert loaded.checkpoint["id"] == "ckpt_1"
        assert loaded.pending_writes == [("task_1", "step", "brief")]

        listed = [item async for item in saver.alist(cfg)]
        assert len(listed) == 1


@pytest.mark.asyncio
async def test_coordinator_disabled_flag_noops_and_interrupt_resumes_to_waiting_external() -> None:
    url = _require_pg17_url()
    async with _isolated_pr3_db(url, "pr3_graph") as sm:
        await _seed_v1_run(sm, approved_all=False)

        # 1. Disabled by default: coordinator no-ops
        disabled_coord = WorkflowCoordinatorWorker(
            settings=Settings(
                icpe_env="test",
                database_url="postgresql+asyncpg://icpe:icpe@localhost:5432/icpe_test",
                database_url_sync="postgresql+psycopg://icpe:icpe@localhost:5432/icpe_test",
                cp07_workflows_enabled=False,
            ),
            session_factory=sm,
        )
        assert await disabled_coord.process_once() == 0

        # 2. Enabled: claims run, completes keyword, interrupts at brief, releases lease
        coord = WorkflowCoordinatorWorker(
            settings=_enabled_settings(),
            session_factory=sm,
        )
        processed = await coord.process_once()
        assert processed == 1

        async with open_tenant_session("ten_a", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_1"))
            ).scalar_one()
            approvals = list(
                (
                    await db.execute(
                        select(WorkflowApprovalRequest).where(
                            WorkflowApprovalRequest.run_id == "wfr_1"
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert run.status == "waiting_approval", run.error_message
            assert run.worker_id is None
            assert run.lease_expires_at is None
            assert run.fencing_token == 1
            assert len(approvals) == 1
            assert approvals[0].target_type == "brief"
            assert approvals[0].status == "pending"


@pytest.mark.asyncio
async def test_coordinator_wp_draft_create_parks_waiting_external_idempotently() -> None:
    url = _require_pg17_url()
    async with _isolated_pr3_db(url, "pr3_wp_ext") as sm:
        await _seed_v1_run(sm, approved_all=True)

        preflight_mock = AsyncMock()
        preflight_mock.run_preflight.return_value = WordPressPreflightReport(
            ok=True,
            project_id="proj_1",
            site_id="site_1",
            tenant_id="ten_a",
            article_id="art_1",
            article_version=1,
            seo_enrichment_id="seo_1",
            seo_version=1,
            language="fa",
            blocking_errors=[],
            warnings=[],
        )
        wp_pub_mock = AsyncMock()
        wp_pub_mock.enqueue_create_draft.return_value = WordPressSyncJob(
            id="wpj_1",
            tenant_id="ten_a",
            site_id="site_1",
            project_id="proj_1",
            article_id="art_1",
            article_version=1,
            seo_enrichment_id="seo_1",
            seo_version=1,
            job_type="create_draft",
            status="queued",
            idempotency_key="idem_wp_1",
            approved_by="workflow-coordinator",
        )

        def _deps_factory(sf: async_sessionmaker[AsyncSession]) -> V1GraphDeps:
            wf_repo = WorkflowRepository()
            project_repo = ContentProjectRepository()
            article_repo = ArticleRepository()
            seo_repo = SeoEnrichmentRepository()
            return V1GraphDeps(
                session_factory=sf,
                wf_repo=wf_repo,
                wf_approval_svc=WorkflowApprovalService(
                    workflow_repo=wf_repo,
                    project_repo=project_repo,
                    article_repo=article_repo,
                    seo_repo=seo_repo,
                    preflight_svc=preflight_mock,
                ),
                project_repo=project_repo,
                article_repo=article_repo,
                seo_repo=seo_repo,
                preflight_svc=preflight_mock,
                wp_publish_svc=wp_pub_mock,
            )

        coord = WorkflowCoordinatorWorker(
            settings=_enabled_settings(),
            session_factory=sm,
            graph_deps_factory=_deps_factory,
        )
        assert await coord.process_once() == 1

        wp_pub_mock.enqueue_create_draft.assert_awaited_once()
        _, kwargs = wp_pub_mock.enqueue_create_draft.await_args
        assert kwargs["confirm_draft_only"] is True

        async with open_tenant_session("ten_a", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_1"))
            ).scalar_one()
            steps = list(
                (await db.execute(select(WorkflowStepRun).where(WorkflowStepRun.run_id == "wfr_1")))
                .scalars()
                .all()
            )
            wp_step = [s for s in steps if s.step_key == "wp_draft_create"][0]
            assert run.status == "waiting_external"
            assert run.worker_id is None
            assert wp_step.status == "waiting_external"
            assert wp_step.domain_job_id == "wpj_1"


@pytest.mark.asyncio
async def test_fencing_stale_worker_and_lease_reconciliation_requires_attention_and_retry() -> None:
    url = _require_pg17_url()
    async with _isolated_pr3_db(url, "pr3_fence") as sm:
        await _seed_v1_run(sm, run_id="wfr_normal")
        wf_repo = WorkflowRepository()
        past = datetime.now(UTC) - timedelta(minutes=5)

        # 1. Claim run, then simulate stale fencing token write rejection
        async with open_tenant_session("ten_a", session_factory=sm) as db:
            claimed = await wf_repo.claim_run_for_tenant(
                db,
                tenant_id="ten_a",
                run_id="wfr_normal",
                worker_id="w1",
                lease_seconds=120,
            )
            assert claimed is not None and claimed.fencing_token == 1
            # Stale token 0 is rejected
            stale_ok = await wf_repo.fenced_update_run(
                db,
                tenant_id="ten_a",
                run_id="wfr_normal",
                worker_id="w1",
                fencing_token=0,
                status="completed",
            )
            assert stale_ok is False
            # Force lease expiration on normal step -> reconciles to retry_scheduled
            claimed.lease_expires_at = past
            claimed.current_step_key = "brief"
            dispatch = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_normal")
                )
            ).scalar_one()
            dispatch.lease_expires_at = past
            await db.commit()

        coord = WorkflowCoordinatorWorker(settings=_enabled_settings(), session_factory=sm)
        leases_reconciled, _ = await coord.reconcile_once()
        assert leases_reconciled == 1

        async with open_tenant_session("ten_a", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_normal"))
            ).scalar_one()
            assert run.status == "retry_scheduled"
            assert run.attempt_count == 1

            # 2. Lease expiration during wp_draft_create -> requires_attention (ambiguous external)
            await db.execute(
                text(
                    """
                    UPDATE workflow_runs
                    SET status = 'running', current_step_key = 'wp_draft_create',
                        worker_id = 'w2', lease_expires_at = :past
                    WHERE id = 'wfr_normal'
                    """
                ),
                {"past": past},
            )
            await db.execute(
                text(
                    """
                    UPDATE workflow_dispatch
                    SET status = 'claimed', lease_expires_at = :past
                    WHERE run_id = 'wfr_normal'
                    """
                ),
                {"past": past},
            )
            await db.commit()

        leases_reconciled2, _ = await coord.reconcile_once()
        assert leases_reconciled2 == 1

        async with open_tenant_session("ten_a", session_factory=sm) as db:
            run2 = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_normal"))
            ).scalar_one()
            assert run2.status == "requires_attention"
            assert run2.error_code == "ambiguous_external_write"


@pytest.mark.asyncio
async def test_two_runs_same_target_approval_conflict_and_single_run_resume() -> None:
    from icpe.repositories.content import ContentPageRepository
    from icpe.repositories.seo import TrustedSourceRepository
    from icpe.repositories.sites import SiteRepository
    from icpe.security.secrets import CredentialVault
    from icpe.services.approval_service import ApprovalService
    from icpe.services.article_service import ArticleService
    from icpe.services.content_project_service import ContentProjectService
    from icpe.services.seo_service import SeoEnrichmentService

    url = _require_pg17_url()
    async with _isolated_pr3_db(url, "pr3_two_runs") as sm:
        await _seed_v1_run(sm, run_id="wfr_a", approved_all=False)
        now = datetime.now(UTC)
        async with open_tenant_session("ten_a", session_factory=sm) as db:
            db.add(
                WorkflowRun(
                    id="wfr_b",
                    tenant_id="ten_a",
                    definition_version_id="wfdv_1",
                    project_id="proj_1",
                    site_id="site_1",
                    status="queued",
                    version=1,
                    idempotency_key="idem_wfr_b",
                )
            )
            await db.flush()
            db.add(
                WorkflowDispatch(
                    run_id="wfr_b",
                    tenant_id="ten_a",
                    status="queued",
                    available_at=now,
                )
            )
            await db.commit()

        coord = WorkflowCoordinatorWorker(settings=_enabled_settings(), session_factory=sm)
        # 1. Run A executes first -> creates brief approval owned by wfr_a and waits
        assert await coord.execute_run(tenant_id="ten_a", run_id="wfr_a") is True
        # 2. Run B targets the same entity -> MUST NOT reuse wfr_a's approval or stay waiting
        assert await coord.execute_run(tenant_id="ten_a", run_id="wfr_b") is True

        async with open_tenant_session("ten_a", session_factory=sm) as db:
            run_a = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_a"))
            ).scalar_one()
            run_b = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_b"))
            ).scalar_one()
            approvals = list((await db.execute(select(WorkflowApprovalRequest))).scalars().all())
            assert run_a.status == "waiting_approval"
            assert run_b.status == "requires_attention"
            assert run_b.error_code == "approval_target_conflict"
            assert len(approvals) == 1
            assert approvals[0].run_id == "wfr_a"
            wfa_a_id = approvals[0].id

        # 3. Approving wfr_a's approval resumes wfr_a cleanly; wfr_b remains requires_attention
        project_repo = ContentProjectRepository()
        article_repo = ArticleRepository()
        seo_repo = SeoEnrichmentRepository()
        wf_repo = WorkflowRepository()
        vault = CredentialVault(fallback_seed="test-seed", allow_ephemeral=True)
        wf_approval_svc = WorkflowApprovalService(
            workflow_repo=wf_repo,
            project_repo=project_repo,
            article_repo=article_repo,
            seo_repo=seo_repo,
            project_svc=ContentProjectService(
                project_repo=project_repo,
                content_repo=ContentPageRepository(),
                task_router=AsyncMock(),
            ),
            article_svc=ArticleService(
                project_repo=project_repo,
                article_repo=article_repo,
                task_router=AsyncMock(),
            ),
            seo_svc=SeoEnrichmentService(
                project_repo=project_repo,
                article_repo=article_repo,
                seo_repo=seo_repo,
                trusted_source_repo=TrustedSourceRepository(),
                content_page_repo=ContentPageRepository(),
                site_repo=SiteRepository(vault),
                task_router=AsyncMock(),
            ),
            approval_svc=ApprovalService(),
        )
        async with open_tenant_session("ten_a", session_factory=sm) as db:
            dec = await wf_approval_svc.decide_approval(
                db,
                tenant_id="ten_a",
                approval_id=wfa_a_id,
                decision="approved",
                expected_version=1,
                reason="approve run A",
                actor="usr_1",
                actor_role="editor",
            )
            await db.commit()
            assert dec.should_wakeup is True
            assert dec.run.status == "queued"

        # Run A resumes from checkpoint to article approval; Run B is unaffected
        assert await coord.execute_run(tenant_id="ten_a", run_id="wfr_a") is True
        async with open_tenant_session("ten_a", session_factory=sm) as db:
            run_a = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_a"))
            ).scalar_one()
            run_b = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_b"))
            ).scalar_one()
            approvals_a = list(
                (
                    await db.execute(
                        select(WorkflowApprovalRequest).where(
                            WorkflowApprovalRequest.run_id == "wfr_a",
                            WorkflowApprovalRequest.status == "pending",
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert run_a.status == "waiting_approval"
            assert len(approvals_a) == 1
            assert approvals_a[0].target_type == "article"
            assert run_b.status == "requires_attention"


@pytest.mark.asyncio
async def test_stale_fencing_on_approval_conflict_and_unrelated_validation_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from icpe.db.workflow_models import WorkflowEvent
    from icpe.repositories.base import ValidationConflictError
    from icpe.workflows.v1_graph import ApprovalTargetConflictError

    url = _require_pg17_url()
    async with _isolated_pr3_db(url, "pr3_fence_conf") as sm:
        await _seed_v1_run(sm, run_id="wfr_fence", approved_all=False)

        # 1. Simulate worker losing fencing_token right before ApprovalTargetConflictError handling
        class _FakeGraphLostFence:
            async def ainvoke(self, *_args: object, **_kwargs: object) -> object:
                # Another worker steals the lease (fencing_token incremented in DB)
                async with open_tenant_session("ten_a", session_factory=sm) as db:
                    await db.execute(
                        text(
                            "UPDATE workflow_runs SET fencing_token = 99, worker_id = 'other_w' "
                            "WHERE id = 'wfr_fence'"
                        )
                    )
                    await db.commit()
                raise ApprovalTargetConflictError("simulated conflict after fence loss")

            async def aupdate_state(self, *_args: object, **_kwargs: object) -> None:
                return None

        monkeypatch.setattr(
            "icpe.workers.workflow_coordinator.compile_v1_content_graph",
            lambda **_kw: _FakeGraphLostFence(),
        )
        coord = WorkflowCoordinatorWorker(
            settings=_enabled_settings(), session_factory=sm, worker_id="stale_w"
        )
        # Must return False and NOT mutate steps or append approval_conflict event
        assert await coord.execute_run(tenant_id="ten_a", run_id="wfr_fence") is False

        async with open_tenant_session("ten_a", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_fence"))
            ).scalar_one()
            events = list(
                (await db.execute(select(WorkflowEvent).where(WorkflowEvent.run_id == "wfr_fence")))
                .scalars()
                .all()
            )
            steps = list(
                (
                    await db.execute(
                        select(WorkflowStepRun).where(WorkflowStepRun.run_id == "wfr_fence")
                    )
                )
                .scalars()
                .all()
            )
            assert run.fencing_token == 99
            assert run.worker_id == "other_w"
            assert all(e.event_type != "workflow.run.approval_conflict" for e in events)
            assert all(s.status != "requires_attention" for s in steps)

            # Reset run to queued for unrelated ValidationConflictError check
            await db.execute(
                text(
                    "UPDATE workflow_runs SET status = 'queued', worker_id = NULL, "
                    "lease_expires_at = NULL WHERE id = 'wfr_fence'"
                )
            )
            await db.commit()

        # 2. Unrelated ValidationConflictError is NOT mislabeled as approval_target_conflict
        class _FakeGraphValidationErr:
            async def ainvoke(self, *_args: object, **_kwargs: object) -> object:
                raise ValidationConflictError("unrelated domain validation error")

            async def aupdate_state(self, *_args: object, **_kwargs: object) -> None:
                return None

        monkeypatch.setattr(
            "icpe.workers.workflow_coordinator.compile_v1_content_graph",
            lambda **_kw: _FakeGraphValidationErr(),
        )
        assert await coord.execute_run(tenant_id="ten_a", run_id="wfr_fence") is True

        async with open_tenant_session("ten_a", session_factory=sm) as db:
            run2 = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_fence"))
            ).scalar_one()
            assert run2.status == "retry_scheduled"
            assert run2.error_code != "approval_target_conflict"
