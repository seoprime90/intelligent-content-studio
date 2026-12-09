"""CP07-PR6b tests: worker crash/recovery, infra faults, terminal WP states, and PG17 RLS."""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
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
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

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
    WorkflowEvent,
    WorkflowRun,
    WorkflowStepRun,
)
from icpe.db.wp_models import WordPressSyncJob
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.base import EntityNotFoundError
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.seo import SeoEnrichmentRepository
from icpe.repositories.workflows import WorkflowRepository
from icpe.services.workflow_approval_service import WorkflowApprovalService
from icpe.services.wp_preflight_service import WordPressPreflightReport
from icpe.services.wp_wakeup import WordPressWakeupBus
from icpe.workers.workflow_coordinator import WorkflowCoordinatorWorker
from icpe.workflows.checkpointer import TenantPostgresCheckpointSaver
from icpe.workflows.v1_graph import V1GraphDeps

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _require_pg17_url() -> str:
    url = os.environ.get("ICPE_TEST_DATABASE_URL") or get_settings().database_url
    if not url.startswith("postgresql"):
        pytest.skip("PostgreSQL 17 required for CP07-PR6b tests.")
    return url


@asynccontextmanager
async def _isolated_pr6b_db(
    base_url: str, db_suffix: str
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    parsed = make_url(base_url)
    base_db = parsed.database or "icpe_test"
    isolated_db = f"{base_db}_{db_suffix}_{uuid.uuid4().hex[:8]}_test"
    admin_sync_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    mig_async_url = parsed.set(database=isolated_db).render_as_string(hide_password=False)
    mig_sync_url = derive_sync_database_url(mig_async_url)
    created_db = False

    def _create_and_migrate() -> None:
        nonlocal created_db
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{isolated_db}"')
            created_db = True
            conn.execute(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                        CREATE ROLE icpe_app_runtime LOGIN PASSWORD 'runtime_test_pw' NOBYPASSRLS;
                    END IF;
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                        CREATE ROLE icpe_mcp_readonly LOGIN PASSWORD 'mcp_test_pw' NOBYPASSRLS;
                    END IF;
                END $$;
                """
            )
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

    engine = None
    try:
        await asyncio.to_thread(_create_and_migrate)
        engine = create_async_engine(mig_async_url, pool_size=10, max_overflow=10)
        sm = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        yield sm
    finally:
        if engine is not None:
            await engine.dispose()
        if created_db:
            await asyncio.to_thread(_drop)


async def _seed_project_and_run(
    sm: async_sessionmaker[AsyncSession],
    *,
    tenant_id: str,
    run_id: str,
    suffix: str = "1",
    run_status: str = "queued",
    dispatch_status: str = "queued",
) -> None:
    now = datetime.now(UTC)
    proj_id = f"proj_{suffix}"
    site_id = f"site_{suffix}"
    art_id = f"art_{suffix}"
    brief_id = f"brief_{suffix}"
    seo_id = f"seo_{suffix}"

    async with sm() as db:
        db.add(Tenant(id=tenant_id, name=f"Tenant {tenant_id}"))
        await db.commit()
    async with open_tenant_session(tenant_id, session_factory=sm) as db:
        db.add(
            Site(
                id=site_id,
                tenant_id=tenant_id,
                name=f"Site {suffix}",
                domain=f"{suffix}.example.com",
                base_url=f"https://{suffix}.example.com",
            )
        )
        await db.flush()
        db.add(
            KeywordSource(
                id=f"kws_{suffix}",
                tenant_id=tenant_id,
                site_id=site_id,
                provider="gsc",
                label="GSC",
            )
        )
        await db.flush()
        db.add(
            Keyword(
                id=f"kw_{suffix}",
                tenant_id=tenant_id,
                site_id=site_id,
                source_id=f"kws_{suffix}",
                display_keyword="seo workflow",
                normalized_keyword="seo workflow",
            )
        )
        await db.flush()
        db.add(
            ContentProject(
                id=proj_id,
                tenant_id=tenant_id,
                site_id=site_id,
                title=f"Project {suffix}",
                status="approved",
            )
        )
        await db.flush()
        db.add(
            ContentProjectKeyword(
                id=f"cpk_{suffix}",
                tenant_id=tenant_id,
                project_id=proj_id,
                site_id=site_id,
                keyword_id=f"kw_{suffix}",
                role="primary",
            )
        )
        db.add(
            ContentBrief(
                id=brief_id,
                tenant_id=tenant_id,
                project_id=proj_id,
                site_id=site_id,
                version=1,
                status="approved",
                eligible_for_production=True,
                brief_json={"topic": "seo"},
            )
        )
        await db.flush()
        db.add(
            Article(
                id=art_id,
                tenant_id=tenant_id,
                project_id=proj_id,
                site_id=site_id,
                brief_id=brief_id,
                version=1,
                status="approved",
                ready_for_handoff=True,
                title="Article",
                blocks_json=[{"type": "paragraph", "text": "Hello"}],
                serialized_html="<p>Hello</p>",
                word_count=1,
            )
        )
        await db.flush()
        db.add(
            ArticleSeoEnrichment(
                id=seo_id,
                tenant_id=tenant_id,
                project_id=proj_id,
                site_id=site_id,
                article_id=art_id,
                version=1,
                status="approved",
                ready_for_handoff=True,
                seo_title="Title",
                meta_description="Desc",
                slug=f"article-{suffix}",
                focus_keyword="seo workflow",
                validation_passed=True,
            )
        )
        await db.flush()
        proj = (
            await db.execute(select(ContentProject).where(ContentProject.id == proj_id))
        ).scalar_one()
        proj.approved_brief_id = brief_id
        proj.approved_article_id = art_id
        proj.approved_seo_enrichment_id = seo_id

        db.add(
            WorkflowDefinition(
                id=f"wfd_{suffix}",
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
                id=f"wfdv_{suffix}",
                tenant_id=tenant_id,
                definition_id=f"wfd_{suffix}",
                version=1,
                graph_json={"template": "content_v1_keyword_to_wp_draft"},
                config_json={},
                created_by="test",
            )
        )
        await db.flush()
        db.add(
            WorkflowRun(
                id=run_id,
                tenant_id=tenant_id,
                definition_version_id=f"wfdv_{suffix}",
                project_id=proj_id,
                site_id=site_id,
                status=run_status,
                version=1,
                idempotency_key=f"idem_{run_id}",
                attempt_count=0,
            )
        )
        await db.flush()
        db.add(
            WorkflowDispatch(
                run_id=run_id,
                tenant_id=tenant_id,
                status=dispatch_status,
                available_at=now,
            )
        )
        await db.commit()


async def test_worker_crash_lease_expiry_and_fencing_rejection() -> None:
    """Simulated crash mid-step -> lease expiry -> second worker reclaims; stale worker rejected."""
    base_url = _require_pg17_url()
    async with _isolated_pr6b_db(base_url, "pr6b_crash") as sm:
        await _seed_project_and_run(sm, tenant_id="ten_crash", run_id="wfr_crash")

        entered_media = asyncio.Event()
        block_worker_1 = asyncio.Event()
        first_call = True

        async def _preflight(db: AsyncSession, *, tenant_id: str, project_id: str):
            nonlocal first_call
            del db
            if first_call:
                first_call = False
                entered_media.set()
                await block_worker_1.wait()
            return WordPressPreflightReport(
                ok=True,
                project_id=project_id,
                site_id="site_1",
                tenant_id=tenant_id,
                article_id="art_1",
                language="fa",
            )

        preflight_svc = AsyncMock()
        preflight_svc.run_preflight = _preflight

        wp_publish_svc = AsyncMock()

        async def _enqueue(db: AsyncSession, *, tenant_id: str, project_id: str, **_kw):
            job = WordPressSyncJob(
                id="wpj_crash_1",
                tenant_id=tenant_id,
                site_id="site_1",
                project_id=project_id,
                article_id="art_1",
                article_version=1,
                seo_enrichment_id="seo_1",
                seo_version=1,
                idempotency_key="idem_wpj_crash_1",
                job_type="create_draft",
                requested_status="draft",
                status="completed",
            )
            db.add(job)
            await db.flush()
            return job

        wp_publish_svc.enqueue_create_draft = _enqueue

        def _deps_factory(sf: async_sessionmaker[AsyncSession]) -> V1GraphDeps:
            return V1GraphDeps(
                session_factory=sf,
                wf_repo=WorkflowRepository(),
                wf_approval_svc=WorkflowApprovalService(),
                project_repo=ContentProjectRepository(),
                article_repo=ArticleRepository(),
                seo_repo=SeoEnrichmentRepository(),
                preflight_svc=preflight_svc,
                wp_publish_svc=wp_publish_svc,
            )

        worker1 = WorkflowCoordinatorWorker(
            settings=Settings(cp07_workflows_enabled=True),
            session_factory=sm,
            worker_id="coord-crash-1",
            lease_seconds=120,
            heartbeat_seconds=60.0,
            wakeup_bus=AsyncMock(),
            graph_deps_factory=_deps_factory,
        )

        # Worker 1 claims and stalls inside media_readiness; simulate abrupt crash.
        w1_task = asyncio.create_task(
            worker1.execute_run(tenant_id="ten_crash", run_id="wfr_crash")
        )
        await entered_media.wait()
        w1_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await w1_task

        # Verify lease is expired in PG17 and reconcile_once reclaims it.
        async with open_tenant_session("ten_crash", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_crash"))
            ).scalar_one()
            assert run.status == "running"
            assert run.fencing_token == 1
            run.lease_expires_at = datetime.now(UTC) - timedelta(seconds=10)
            disp = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_crash")
                )
            ).scalar_one()
            disp.lease_expires_at = datetime.now(UTC) - timedelta(seconds=10)
            await db.commit()

        worker2 = WorkflowCoordinatorWorker(
            settings=Settings(cp07_workflows_enabled=True),
            session_factory=sm,
            worker_id="coord-crash-2",
            wakeup_bus=AsyncMock(),
            graph_deps_factory=_deps_factory,
        )
        leases_reclaimed, _ = await worker2.reconcile_once()
        assert leases_reclaimed == 1

        # Verify retry_scheduled and make backoff due for deterministic resume.
        async with open_tenant_session("ten_crash", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_crash"))
            ).scalar_one()
            assert run.status == "retry_scheduled"
            disp = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_crash")
                )
            ).scalar_one()
            disp.available_at = datetime.now(UTC) - timedelta(seconds=1)
            await db.commit()

        # Stale worker1 attempting fenced update with fencing_token=1 is rejected.
        async with open_tenant_session("ten_crash", session_factory=sm) as db:
            stale_ok = await WorkflowRepository().fenced_update_run(
                db,
                tenant_id="ten_crash",
                run_id="wfr_crash",
                worker_id="coord-crash-1",
                fencing_token=1,
                status="failed",
                error_code="stale_write",
            )
            await db.rollback()
            assert stale_ok is False

        # Worker 2 resumes from non-interrupt checkpoint -> parks at wp_draft_gate interrupt.
        assert await worker2.process_once() == 1
        async with open_tenant_session("ten_crash", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_crash"))
            ).scalar_one()
            assert run.status == "waiting_approval"
            assert run.fencing_token == 2
            appr = (
                await db.execute(
                    select(WorkflowApprovalRequest).where(
                        WorkflowApprovalRequest.run_id == "wfr_crash",
                        WorkflowApprovalRequest.status == "pending",
                    )
                )
            ).scalar_one()
            appr_id, appr_ver = appr.id, appr.version

        # Approve wp_draft_gate -> Worker 2 resumes interrupt via Command(resume) -> ends.
        async with open_tenant_session("ten_crash", session_factory=sm) as db:
            await WorkflowApprovalService(preflight_svc=preflight_svc).decide_approval(
                db,
                tenant_id="ten_crash",
                approval_id=appr_id,
                decision="approved",
                expected_version=appr_ver,
                reason="approved after recovery",
                actor="editor-1",
                actor_role="editor",
            )
            await db.commit()

        assert await worker2.process_once() == 1
        async with open_tenant_session("ten_crash", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_crash"))
            ).scalar_one()
            steps = (
                (
                    await db.execute(
                        select(WorkflowStepRun).where(WorkflowStepRun.run_id == "wfr_crash")
                    )
                )
                .scalars()
                .all()
            )
            assert run.status == "completed"
            assert run.fencing_token == 3
            assert all(s.status == "completed" for s in steps)


@pytest.mark.parametrize(
    ("wp_status", "expected_run_status", "expected_step_status"),
    [
        ("partial_failure", "requires_attention", "requires_attention"),
        ("requires_attention", "requires_attention", "requires_attention"),
        ("failed", "failed", "failed"),
        ("preflight_failed", "requires_attention", "requires_attention"),
        ("cancelled", "cancelled", "cancelled"),
    ],
)
async def test_all_terminal_wp_sync_job_states_reconciliation(
    wp_status: str,
    expected_run_status: str,
    expected_step_status: str,
) -> None:
    """All terminal WordPressSyncJob states map deterministically and cancel dispatch."""
    base_url = _require_pg17_url()
    async with _isolated_pr6b_db(base_url, f"pr6b_wp_{wp_status}") as sm:
        await _seed_project_and_run(
            sm,
            tenant_id="ten_wp",
            run_id="wfr_wp",
            run_status="waiting_external",
            dispatch_status="parked",
        )
        async with open_tenant_session("ten_wp", session_factory=sm) as db:
            db.add(
                WordPressSyncJob(
                    id="wpj_term",
                    tenant_id="ten_wp",
                    site_id="site_1",
                    project_id="proj_1",
                    article_id="art_1",
                    article_version=1,
                    seo_enrichment_id="seo_1",
                    seo_version=1,
                    idempotency_key=f"idem_wpj_{wp_status}",
                    job_type="create_draft",
                    requested_status="draft",
                    status=wp_status,
                    error_code="wp_err_code" if wp_status != "cancelled" else None,
                    error_message="WP terminal error" if wp_status != "cancelled" else None,
                )
            )
            db.add(
                WorkflowStepRun(
                    id="wfs_wp",
                    tenant_id="ten_wp",
                    run_id="wfr_wp",
                    step_key="wp_draft_create",
                    attempt=1,
                    status="waiting_external",
                    domain_job_id="wpj_term",
                )
            )
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_wp"))
            ).scalar_one()
            run.current_step_key = "wp_draft_create"
            await db.commit()

        worker = WorkflowCoordinatorWorker(
            settings=Settings(cp07_workflows_enabled=True),
            session_factory=sm,
            worker_id="coord-wp-term",
            wakeup_bus=AsyncMock(),
        )
        assert await worker.reconcile_external_jobs() == 1
        # Duplicate reconciliation is an idempotent no-op.
        assert await worker.reconcile_external_jobs() == 0

        async with open_tenant_session("ten_wp", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_wp"))
            ).scalar_one()
            step = (
                await db.execute(select(WorkflowStepRun).where(WorkflowStepRun.id == "wfs_wp"))
            ).scalar_one()
            disp = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_wp")
                )
            ).scalar_one()
            assert run.status == expected_run_status
            assert step.status == expected_step_status
            assert disp.status == "cancelled"


async def test_redis_unavailable_and_crash_before_wakeup_recovery() -> None:
    """Redis outage does not fail reconciliation; PG polling recovers queued run."""
    base_url = _require_pg17_url()
    async with _isolated_pr6b_db(base_url, "pr6b_redis_down") as sm:
        await _seed_project_and_run(
            sm,
            tenant_id="ten_redis",
            run_id="wfr_redis",
            run_status="waiting_external",
            dispatch_status="parked",
        )
        async with open_tenant_session("ten_redis", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_redis"))
            ).scalar_one()
            run.current_step_key = "media_readiness"
            db.add(
                WorkflowStepRun(
                    id="wfs_redis_media",
                    tenant_id="ten_redis",
                    run_id="wfr_redis",
                    step_key="media_readiness",
                    attempt=1,
                    status="waiting_external",
                )
            )
            await db.commit()

        async def _ok_preflight(db: AsyncSession, *, tenant_id: str, project_id: str):
            del db
            return WordPressPreflightReport(
                ok=True,
                project_id=project_id,
                site_id="site_1",
                tenant_id=tenant_id,
                article_id="art_1",
                language="fa",
            )

        preflight_svc = AsyncMock()
        preflight_svc.run_preflight = _ok_preflight

        def _deps_factory(sf: async_sessionmaker[AsyncSession]) -> V1GraphDeps:
            return V1GraphDeps(
                session_factory=sf,
                wf_repo=WorkflowRepository(),
                wf_approval_svc=WorkflowApprovalService(),
                project_repo=ContentProjectRepository(),
                article_repo=ArticleRepository(),
                seo_repo=SeoEnrichmentRepository(),
                preflight_svc=preflight_svc,
                wp_publish_svc=AsyncMock(),
            )

        # Point wakeup bus at an unreachable Redis port to simulate Redis outage.
        unreachable_bus = WordPressWakeupBus(redis_url="redis://127.0.0.1:6399/0")
        worker = WorkflowCoordinatorWorker(
            settings=Settings(cp07_workflows_enabled=True),
            session_factory=sm,
            worker_id="coord-redis-down",
            wakeup_bus=unreachable_bus,
            graph_deps_factory=_deps_factory,
        )

        try:
            assert await worker.reconcile_external_jobs() == 1
        finally:
            await unreachable_bus.aclose()

        async with open_tenant_session("ten_redis", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_redis"))
            ).scalar_one()
            disp = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_redis")
                )
            ).scalar_one()
            assert run.status == "queued"
            assert disp.status == "queued"

        # Next PG polling cycle picks up the queued run without Redis wakeup.
        assert await worker.process_once() == 1
        async with open_tenant_session("ten_redis", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_redis"))
            ).scalar_one()
            assert run.status == "waiting_approval"


async def test_lock_timeout_rollback_and_graceful_shutdown() -> None:
    """Lock timeout rolls back cleanly without corrupting state; shutdown stops new claims."""
    base_url = _require_pg17_url()
    async with _isolated_pr6b_db(base_url, "pr6b_lock_stop") as sm:
        await _seed_project_and_run(
            sm,
            tenant_id="ten_lock",
            run_id="wfr_lock",
            suffix="1",
            run_status="waiting_external",
            dispatch_status="parked",
        )
        async with open_tenant_session("ten_lock", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_lock"))
            ).scalar_one()
            run.current_step_key = "media_readiness"
            db.add(
                WorkflowStepRun(
                    id="wfs_lock_media",
                    tenant_id="ten_lock",
                    run_id="wfr_lock",
                    step_key="media_readiness",
                    attempt=1,
                    status="waiting_external",
                )
            )
            await db.commit()

        async def _ok_preflight(db: AsyncSession, *, tenant_id: str, project_id: str):
            del db
            return WordPressPreflightReport(
                ok=True,
                project_id=project_id,
                site_id="site_1",
                tenant_id=tenant_id,
                article_id="art_1",
                language="fa",
            )

        preflight_svc = AsyncMock()
        preflight_svc.run_preflight = _ok_preflight

        def _deps_factory(sf: async_sessionmaker[AsyncSession]) -> V1GraphDeps:
            return V1GraphDeps(
                session_factory=sf,
                wf_repo=WorkflowRepository(),
                wf_approval_svc=WorkflowApprovalService(),
                project_repo=ContentProjectRepository(),
                article_repo=ArticleRepository(),
                seo_repo=SeoEnrichmentRepository(),
                preflight_svc=preflight_svc,
                wp_publish_svc=AsyncMock(),
            )

        worker = WorkflowCoordinatorWorker(
            settings=Settings(cp07_workflows_enabled=True),
            session_factory=sm,
            worker_id="coord-lock-1",
            wakeup_bus=AsyncMock(),
            graph_deps_factory=_deps_factory,
        )

        # Hold ContentProject lock while forcing a 50ms lock_timeout -> OperationalError.
        orig_set_lock = worker._wf_repo.set_lock_timeout

        async def _short_lock_timeout(db: AsyncSession, *, timeout_ms: int = 5000) -> None:
            del timeout_ms
            await orig_set_lock(db, timeout_ms=50)

        worker._wf_repo.set_lock_timeout = _short_lock_timeout  # type: ignore[method-assign]

        lock_held = asyncio.Event()
        release_lock = asyncio.Event()

        async def _hold_project_lock() -> None:
            async with open_tenant_session("ten_lock", session_factory=sm) as db:
                await db.execute(
                    select(ContentProject).where(ContentProject.id == "proj_1").with_for_update()
                )
                lock_held.set()
                await release_lock.wait()
                await db.rollback()

        holder = asyncio.create_task(_hold_project_lock())
        await lock_held.wait()
        with pytest.raises(DBAPIError):
            await worker.reconcile_external_jobs()
        release_lock.set()
        await holder

        # State rolled back cleanly; next reconciliation succeeds.
        async with open_tenant_session("ten_lock", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_lock"))
            ).scalar_one()
            assert run.status == "waiting_external"

        worker._wf_repo.set_lock_timeout = orig_set_lock  # type: ignore[method-assign]
        assert await worker.reconcile_external_jobs() == 1

        # Graceful shutdown prevents claiming queued runs.
        worker.request_shutdown()
        assert await worker.process_once() == 0


async def test_multi_tenant_rls_and_cross_tenant_isolation_pg17() -> None:
    """Two-tenant PG17 RLS (NOBYPASSRLS) & worker/checkpointer isolation verification."""
    base_url = _require_pg17_url()
    async with _isolated_pr6b_db(base_url, "pr6b_rls") as sm:
        await _seed_project_and_run(
            sm, tenant_id="ten_a", run_id="wfr_a", suffix="a", run_status="waiting_external"
        )
        await _seed_project_and_run(
            sm, tenant_id="ten_b", run_id="wfr_b", suffix="b", run_status="waiting_external"
        )

        async with open_tenant_session("ten_b", session_factory=sm) as db:
            db.add(
                WorkflowStepRun(
                    id="wfs_b",
                    tenant_id="ten_b",
                    run_id="wfr_b",
                    step_key="brief",
                    attempt=1,
                    status="waiting_approval",
                )
            )
            db.add(
                WorkflowApprovalRequest(
                    id="wfa_b",
                    tenant_id="ten_b",
                    run_id="wfr_b",
                    step_key="brief",
                    target_type="brief",
                    target_id="brief_b",
                    required_role="editor",
                    status="pending",
                    version=1,
                    approval_context_hash="{}",
                    expires_at=datetime.now(UTC) + timedelta(hours=72),
                )
            )
            db.add(
                WorkflowEvent(
                    id="wfe_b",
                    tenant_id="ten_b",
                    run_id="wfr_b",
                    step_key="brief",
                    event_type="workflow.test.b",
                    actor_type="system",
                    details_json={},
                )
            )
            await db.commit()

        saver_b = TenantPostgresCheckpointSaver(
            session_factory=sm, tenant_id="ten_b", run_id="wfr_b"
        )
        await saver_b.aput(
            {"configurable": {"thread_id": "ten_b:wfr_b", "checkpoint_ns": ""}},
            Checkpoint(
                v=1,
                id="ck_b_1",
                ts=datetime.now(UTC).isoformat(),
                channel_values={"current_step_key": "brief"},
                channel_versions={},
                versions_seen={},
                pending_sends=[],
            ),
            CheckpointMetadata(source="loop", step=1, parents={}),
            {},
        )

        # 1. PG17 RLS under icpe_app_runtime (NOBYPASSRLS) blocks Tenant A access to Tenant B.
        async with sm() as session:
            await session.execute(text("SET LOCAL ROLE icpe_app_runtime"))
            await session.execute(text("SELECT set_config('app.current_tenant_id', 'ten_a', true)"))

            for table, id_col, target_id in [
                ("workflow_runs", "id", "wfr_b"),
                ("workflow_step_runs", "id", "wfs_b"),
                ("workflow_events", "id", "wfe_b"),
                ("workflow_approval_requests", "id", "wfa_b"),
                ("workflow_checkpoints", "run_id", "wfr_b"),
                ("workflow_checkpoint_writes", "run_id", "wfr_b"),
            ]:
                cnt = (
                    await session.execute(
                        text(f"SELECT count(*) FROM {table} WHERE {id_col} = :tid"),
                        {"tid": target_id},
                    )
                ).scalar_one()
                assert cnt == 0, f"Tenant A read Tenant B row from {table}"

            upd = await session.execute(
                text("UPDATE workflow_runs SET status = 'cancelled' WHERE id = 'wfr_b'")
            )
            assert upd.rowcount == 0
            await session.rollback()

        # 2. Repository filters fail closed on cross-tenant IDs.
        repo = WorkflowRepository()
        async with open_tenant_session("ten_a", session_factory=sm) as db:
            with pytest.raises(EntityNotFoundError):
                await repo.get_run(db, tenant_id="ten_a", run_id="wfr_b")
            assert await repo.list_step_runs_for_run(db, tenant_id="ten_a", run_id="wfr_b") == []
            assert await repo.list_events(db, tenant_id="ten_a", run_id="wfr_b") == []
            assert await repo.list_approvals_for_run(db, tenant_id="ten_a", run_id="wfr_b") == []

        # 3. Checkpointer rejects cross-tenant thread_id.
        saver_a = TenantPostgresCheckpointSaver(
            session_factory=sm, tenant_id="ten_a", run_id="wfr_a"
        )
        cross_cfg: RunnableConfig = {
            "configurable": {"thread_id": "ten_b:wfr_b", "checkpoint_ns": ""}
        }
        with pytest.raises(PermissionError, match="Cross-tenant or cross-run thread_id rejected"):
            await saver_a.aget_tuple(cross_cfg)
