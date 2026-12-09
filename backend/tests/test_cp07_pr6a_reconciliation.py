"""CP07-PR6a tests: external waiting/resume, reconciliation, and checkpoint corruption."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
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

from icpe.config import Settings, derive_sync_database_url, get_settings
from icpe.db.media_models import MediaAsset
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
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowDispatch,
    WorkflowEvent,
    WorkflowRun,
    WorkflowStepRun,
)
from icpe.db.wp_models import WordPressSyncJob
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.seo import SeoEnrichmentRepository
from icpe.repositories.workflows import WorkflowRepository
from icpe.services.workflow_approval_service import WorkflowApprovalService
from icpe.services.wp_preflight_service import WordPressPreflightIssue, WordPressPreflightReport
from icpe.workers.workflow_coordinator import WorkflowCoordinatorWorker
from icpe.workflows.checkpointer import (
    CheckpointCorruptionError,
    TenantPostgresCheckpointSaver,
)
from icpe.workflows.v1_graph import V1GraphDeps

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _require_pg17_url() -> str:
    url = os.environ.get("ICPE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("ICPE_TEST_DATABASE_URL is not configured for PostgreSQL 17 PR6a tests")
    return url


@asynccontextmanager
async def _isolated_pr6a_db(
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


async def _seed_approved_project_run(
    sm: async_sessionmaker[AsyncSession],
    *,
    tenant_id: str = "ten_pr6a",
    run_id: str = "wfr_pr6a_1",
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
                domain="pr6a.example.com",
                base_url="https://pr6a.example.com",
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
                display_keyword="seo workflow",
                normalized_keyword="seo workflow",
            )
        )
        await db.flush()
        db.add(
            ContentProject(
                id="proj_1",
                tenant_id=tenant_id,
                site_id="site_1",
                title="PR6a Workflow Project",
                status="approved",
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
                id="brief_1",
                tenant_id=tenant_id,
                project_id="proj_1",
                site_id="site_1",
                version=1,
                status="approved",
                eligible_for_production=True,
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
                brief_id="brief_1",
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
                id="seo_1",
                tenant_id=tenant_id,
                project_id="proj_1",
                site_id="site_1",
                article_id="art_1",
                version=1,
                status="approved",
                ready_for_handoff=True,
                seo_title="Title",
                meta_description="Desc",
                slug="article",
                focus_keyword="seo workflow",
                validation_passed=True,
            )
        )
        await db.flush()
        proj = (
            await db.execute(select(ContentProject).where(ContentProject.id == "proj_1"))
        ).scalar_one()
        proj.approved_brief_id = "brief_1"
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
                graph_json={"nodes": []},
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
                idempotency_key=f"idem-{run_id}",
            )
        )
        await db.flush()
        db.add(
            WorkflowDispatch(
                run_id=run_id,
                tenant_id=tenant_id,
                status="queued",
                available_at=now,
            )
        )
        await db.commit()


async def test_media_readiness_waiting_reconcile_and_authoritative_resume() -> None:
    """Media readiness parks in waiting_external, keeps step pending, and resumes."""
    base_url = _require_pg17_url()
    async with _isolated_pr6a_db(base_url, "pr6a_media") as sm:
        await _seed_approved_project_run(sm, tenant_id="ten_media", run_id="wfr_media")

        media_ready = False
        preflight_calls = 0

        async def _run_preflight(db: AsyncSession, *, tenant_id: str, project_id: str):
            nonlocal preflight_calls
            del db
            preflight_calls += 1
            if not media_ready:
                return WordPressPreflightReport(
                    ok=False,
                    project_id=project_id,
                    site_id="site_1",
                    tenant_id=tenant_id,
                    article_id="art_1",
                    language="fa",
                    blocking_errors=[
                        WordPressPreflightIssue(
                            code="media_asset_not_ready",
                            message="Media asset is still processing.",
                        )
                    ],
                )
            return WordPressPreflightReport(
                ok=True,
                project_id=project_id,
                site_id="site_1",
                tenant_id=tenant_id,
                article_id="art_1",
                language="fa",
            )

        preflight_svc = AsyncMock()
        preflight_svc.run_preflight = _run_preflight
        wp_publish_svc = AsyncMock()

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

        wakeup_bus = AsyncMock()
        worker = WorkflowCoordinatorWorker(
            settings=Settings(cp07_workflows_enabled=True),
            session_factory=sm,
            worker_id="coord-media-1",
            wakeup_bus=wakeup_bus,
            graph_deps_factory=_deps_factory,
        )

        # 1. Execute until media_readiness parks in waiting_external.
        assert await worker.process_once() == 1
        async with open_tenant_session("ten_media", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_media"))
            ).scalar_one()
            steps = (
                (
                    await db.execute(
                        select(WorkflowStepRun)
                        .where(WorkflowStepRun.run_id == "wfr_media")
                        .order_by(WorkflowStepRun.created_at.asc())
                    )
                )
                .scalars()
                .all()
            )
            assert run.status == "waiting_external", f"error={run.error_message}"
            assert run.current_step_key == "media_readiness"
            step_by_key = {s.step_key: s for s in steps}
            assert step_by_key["keyword"].status == "completed"
            assert step_by_key["brief"].status == "completed"
            assert step_by_key["article"].status == "completed"
            assert step_by_key["seo"].status == "completed"
            assert step_by_key["media_readiness"].status == "waiting_external"

        # 2. While media is still not ready, reconcile_external_jobs is a no-op.
        assert await worker.reconcile_external_jobs(tenants=["ten_media"]) == 0

        # 3. Media becomes ready; reconcile transitions run->queued and step->pending.
        media_ready = True
        assert await worker.reconcile_external_jobs(tenants=["ten_media"]) == 1
        # Repeated reconciliation is an idempotent no-op.
        assert await worker.reconcile_external_jobs(tenants=["ten_media"]) == 0
        wakeup_bus.publish_wakeup.assert_awaited_once_with(
            job_id="wfr_media", tenant_id="ten_media"
        )

        async with open_tenant_session("ten_media", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_media"))
            ).scalar_one()
            media_step = (
                await db.execute(
                    select(WorkflowStepRun).where(
                        WorkflowStepRun.run_id == "wfr_media",
                        WorkflowStepRun.step_key == "media_readiness",
                    )
                )
            ).scalar_one()
            assert run.status == "queued"
            assert media_step.status == "pending"
            assert media_step.finished_at is None

        # 4. Coordinator resumes LangGraph via ainvoke(None) at media_readiness -> marks completed
        #    and proceeds to wp_draft_gate interrupt without re-executing keyword..seo.
        assert await worker.process_once() == 1
        async with open_tenant_session("ten_media", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_media"))
            ).scalar_one()
            media_step = (
                await db.execute(
                    select(WorkflowStepRun).where(
                        WorkflowStepRun.run_id == "wfr_media",
                        WorkflowStepRun.step_key == "media_readiness",
                    )
                )
            ).scalar_one()
            assert run.status == "waiting_approval"
            assert run.current_step_key == "wp_draft_gate"
            assert media_step.status == "completed"
            assert media_step.finished_at is not None


async def test_wp_draft_create_reconciliation_and_concurrent_idempotency() -> None:
    """Concurrent coordinators reconcile wp_draft_create idempotently and map partial_failure."""
    base_url = _require_pg17_url()
    async with _isolated_pr6a_db(base_url, "pr6a_wp") as sm:
        await _seed_approved_project_run(sm, tenant_id="ten_wp", run_id="wfr_wp_ok")
        now = datetime.now(UTC)

        # Create a second run for partial_failure mapping.
        async with open_tenant_session("ten_wp", session_factory=sm) as db:
            db.add(
                WordPressSyncJob(
                    id="wpj_ok",
                    tenant_id="ten_wp",
                    site_id="site_1",
                    project_id="proj_1",
                    article_id="art_1",
                    article_version=1,
                    seo_enrichment_id="seo_1",
                    seo_version=1,
                    idempotency_key="idem-ok",
                    job_type="create_draft",
                    requested_status="draft",
                    status="completed",
                    wp_post_id="101",
                )
            )
            db.add(
                WorkflowStepRun(
                    id="wfs_wp_ok",
                    tenant_id="ten_wp",
                    run_id="wfr_wp_ok",
                    step_key="wp_draft_create",
                    attempt=1,
                    status="waiting_external",
                    domain_job_id="wpj_ok",
                )
            )
            run_ok = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_wp_ok"))
            ).scalar_one()
            run_ok.status = "waiting_external"
            run_ok.current_step_key = "wp_draft_create"
            disp_ok = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_wp_ok")
                )
            ).scalar_one()
            disp_ok.status = "parked"

            # Second run with partial_failure job
            db.add(
                WorkflowRun(
                    id="wfr_wp_partial",
                    tenant_id="ten_wp",
                    definition_version_id="wfdv_1",
                    project_id="proj_1",
                    site_id="site_1",
                    status="waiting_external",
                    current_step_key="wp_draft_create",
                    version=1,
                    idempotency_key="idem-wfr_wp_partial",
                )
            )
            await db.flush()
            db.add(
                WorkflowDispatch(
                    run_id="wfr_wp_partial",
                    tenant_id="ten_wp",
                    status="parked",
                    available_at=now,
                )
            )
            db.add(
                WordPressSyncJob(
                    id="wpj_partial",
                    tenant_id="ten_wp",
                    site_id="site_1",
                    project_id="proj_1",
                    article_id="art_1",
                    article_version=1,
                    seo_enrichment_id="seo_1",
                    seo_version=1,
                    idempotency_key="idem-partial",
                    job_type="create_draft",
                    requested_status="draft",
                    status="partial_failure",
                    error_code="rankmath_write_failed",
                    error_message="Draft created, Rank Math meta failed.",
                    wp_post_id="102",
                )
            )
            await db.flush()
            db.add(
                WorkflowStepRun(
                    id="wfs_wp_partial",
                    tenant_id="ten_wp",
                    run_id="wfr_wp_partial",
                    step_key="wp_draft_create",
                    attempt=1,
                    status="waiting_external",
                    domain_job_id="wpj_partial",
                )
            )
            await db.commit()

        worker_a = WorkflowCoordinatorWorker(
            settings=Settings(cp07_workflows_enabled=True),
            session_factory=sm,
            worker_id="coord-a",
            wakeup_bus=AsyncMock(),
        )
        worker_b = WorkflowCoordinatorWorker(
            settings=Settings(cp07_workflows_enabled=True),
            session_factory=sm,
            worker_id="coord-b",
            wakeup_bus=AsyncMock(),
        )

        # Race two concurrent coordinators on both runs.
        res_a, res_b = await asyncio.gather(
            worker_a.reconcile_external_jobs(tenants=["ten_wp"]),
            worker_b.reconcile_external_jobs(tenants=["ten_wp"]),
        )
        assert res_a + res_b == 2

        async with open_tenant_session("ten_wp", session_factory=sm) as db:
            r_ok = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_wp_ok"))
            ).scalar_one()
            d_ok = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_wp_ok")
                )
            ).scalar_one()
            ev_ok = (
                (await db.execute(select(WorkflowEvent).where(WorkflowEvent.run_id == "wfr_wp_ok")))
                .scalars()
                .all()
            )
            assert r_ok.status == "completed"
            assert d_ok.status == "completed"
            assert len(ev_ok) == 1

            r_partial = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_wp_partial"))
            ).scalar_one()
            d_partial = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_wp_partial")
                )
            ).scalar_one()
            assert r_partial.status == "requires_attention"
            assert r_partial.error_code == "wp_sync_partial_failure"
            assert d_partial.status == "cancelled"


async def test_checkpoint_metadata_and_pending_writes_corruption_quarantines_run() -> None:
    """Corrupted checkpoint, metadata, or pending-write blobs quarantine the run."""
    base_url = _require_pg17_url()
    async with _isolated_pr6a_db(base_url, "pr6a_corrupt") as sm:
        await _seed_approved_project_run(sm, tenant_id="ten_corrupt", run_id="wfr_corrupt")

        saver = TenantPostgresCheckpointSaver(
            session_factory=sm, tenant_id="ten_corrupt", run_id="wfr_corrupt"
        )
        cfg: RunnableConfig = {
            "configurable": {"thread_id": "ten_corrupt:wfr_corrupt", "checkpoint_ns": ""}
        }
        ck = Checkpoint(
            v=4,
            id="ck_1",
            ts="2026-12-09T00:00:00Z",
            channel_values={"project_id": "proj_1"},
            channel_versions={},
            versions_seen={},
        )
        saved_cfg = await saver.aput(
            cfg, ck, CheckpointMetadata(source="loop", step=1, parents={}), {}
        )
        await saver.aput_writes(saved_cfg, [("ch", {"ok": True})], task_id="task_1")

        # 1. Corrupt pending write blob -> CheckpointCorruptionError
        async with open_tenant_session("ten_corrupt", session_factory=sm) as db:
            await db.execute(
                text(
                    "UPDATE workflow_checkpoint_writes SET value_blob = :bad "
                    "WHERE tenant_id = 'ten_corrupt' AND run_id = 'wfr_corrupt'"
                ),
                {"bad": b"\xc1"},
            )
            await db.commit()
        with pytest.raises(CheckpointCorruptionError, match="Corrupted pending write"):
            await saver.aget_tuple(cfg)

        # 2. Corrupt metadata blob -> CheckpointCorruptionError
        async with open_tenant_session("ten_corrupt", session_factory=sm) as db:
            await db.execute(
                text(
                    "UPDATE workflow_checkpoints SET metadata_blob = :bad "
                    "WHERE tenant_id = 'ten_corrupt' AND run_id = 'wfr_corrupt'"
                ),
                {"bad": b"\xc1"},
            )
            await db.commit()
        with pytest.raises(CheckpointCorruptionError, match="Corrupted checkpoint metadata"):
            await saver.aget_tuple(cfg)

        # 3. Corrupt checkpoint blob -> CheckpointCorruptionError & coordinator quarantines run
        async with open_tenant_session("ten_corrupt", session_factory=sm) as db:
            await db.execute(
                text(
                    "UPDATE workflow_checkpoints SET checkpoint_blob = :bad "
                    "WHERE tenant_id = 'ten_corrupt' AND run_id = 'wfr_corrupt'"
                ),
                {"bad": b"\xc1"},
            )
            await db.commit()
        with pytest.raises(CheckpointCorruptionError, match="Corrupted checkpoint payload"):
            await saver.aget_tuple(cfg)

        worker = WorkflowCoordinatorWorker(
            settings=Settings(cp07_workflows_enabled=True),
            session_factory=sm,
            worker_id="coord-corrupt",
            wakeup_bus=AsyncMock(),
        )
        assert await worker.process_once() == 1
        # Second poll does not crash-loop because dispatch is cancelled.
        assert await worker.process_once() == 0

        async with open_tenant_session("ten_corrupt", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_corrupt"))
            ).scalar_one()
            disp = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_corrupt")
                )
            ).scalar_one()
            events = (
                (
                    await db.execute(
                        select(WorkflowEvent).where(WorkflowEvent.run_id == "wfr_corrupt")
                    )
                )
                .scalars()
                .all()
            )
            assert run.status == "requires_attention"
            assert run.error_code == "checkpoint_corrupted"
            assert disp.status == "cancelled"
            assert any(e.event_type == "workflow.run.checkpoint_corrupted" for e in events)


async def test_media_reconciliation_derives_media_under_project_lock_no_stale_read() -> None:
    """Approved article swap before project lock uses new article and its media locks."""
    base_url = _require_pg17_url()
    async with _isolated_pr6a_db(base_url, "pr6a_stale_media") as sm:
        await _seed_approved_project_run(sm, tenant_id="ten_stale", run_id="wfr_stale")
        async with open_tenant_session("ten_stale", session_factory=sm) as db:
            db.add_all(
                [
                    MediaAsset(
                        id="med_old",
                        tenant_id="ten_stale",
                        site_id="site_1",
                        sha256_original="a" * 64,
                        original_filename="old.png",
                        mime_type="image/png",
                        byte_size=1024,
                        storage_bucket="icpe-test",
                        original_object_key="ten_stale/old.png",
                        status="ready",
                    ),
                    MediaAsset(
                        id="med_new",
                        tenant_id="ten_stale",
                        site_id="site_1",
                        sha256_original="b" * 64,
                        original_filename="new.png",
                        mime_type="image/png",
                        byte_size=1024,
                        storage_bucket="icpe-test",
                        original_object_key="ten_stale/new.png",
                        status="failed",
                    ),
                ]
            )
            art_old = (await db.execute(select(Article).where(Article.id == "art_1"))).scalar_one()
            art_old.blocks_json = [
                {
                    "type": "core/image",
                    "media_asset_id": "med_old",
                    "alt": "old",
                }
            ]
            art_new = Article(
                id="art_2",
                tenant_id="ten_stale",
                site_id="site_1",
                project_id="proj_1",
                brief_id="brief_1",
                version=2,
                title="New Approved Article",
                blocks_json=[
                    {
                        "type": "core/image",
                        "media_asset_id": "med_new",
                        "alt": "new",
                    }
                ],
                status="approved",
                ready_for_handoff=False,
            )
            db.add(art_new)
            await db.flush()
            db.add(
                ArticleSeoEnrichment(
                    id="seo_2",
                    tenant_id="ten_stale",
                    site_id="site_1",
                    project_id="proj_1",
                    article_id="art_2",
                    version=1,
                    status="approved",
                    ready_for_handoff=False,
                    seo_title="Title 2",
                    meta_description="Desc 2",
                    slug="article-2",
                    focus_keyword="seo workflow",
                    validation_passed=True,
                )
            )

            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_stale"))
            ).scalar_one()
            run.status = "waiting_external"
            run.current_step_key = "media_readiness"
            disp = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_stale")
                )
            ).scalar_one()
            disp.status = "parked"
            db.add(
                WorkflowStepRun(
                    id="wfs_stale_media",
                    tenant_id="ten_stale",
                    run_id="wfr_stale",
                    step_key="media_readiness",
                    attempt=1,
                    status="waiting_external",
                )
            )
            await db.commit()

        observed_article_ids: list[str | None] = []

        async def _run_preflight(db: AsyncSession, *, tenant_id: str, project_id: str):
            proj = (
                await db.execute(
                    select(ContentProject).where(
                        ContentProject.id == project_id,
                        ContentProject.tenant_id == tenant_id,
                    )
                )
            ).scalar_one()
            observed_article_ids.append(proj.approved_article_id)
            return WordPressPreflightReport(
                ok=True,
                project_id=project_id,
                site_id="site_1",
                tenant_id=tenant_id,
                article_id=proj.approved_article_id,
                language="fa",
            )

        preflight_svc = AsyncMock()
        preflight_svc.run_preflight = _run_preflight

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
            worker_id="coord-stale-media",
            wakeup_bus=AsyncMock(),
            graph_deps_factory=_deps_factory,
        )

        lock_acquired = asyncio.Event()

        async def _swap_article_under_lock() -> None:
            async with open_tenant_session("ten_stale", session_factory=sm) as db:
                proj = (
                    await db.execute(
                        select(ContentProject)
                        .where(ContentProject.id == "proj_1")
                        .with_for_update()
                    )
                ).scalar_one()
                lock_acquired.set()
                await asyncio.sleep(0.15)
                art_1 = (
                    await db.execute(select(Article).where(Article.id == "art_1"))
                ).scalar_one()
                art_2 = (
                    await db.execute(select(Article).where(Article.id == "art_2"))
                ).scalar_one()
                art_1.ready_for_handoff = False
                seo_1 = (
                    await db.execute(
                        select(ArticleSeoEnrichment).where(ArticleSeoEnrichment.id == "seo_1")
                    )
                ).scalar_one()
                seo_1.ready_for_handoff = False
                await db.flush()
                art_2.ready_for_handoff = True
                seo_2 = (
                    await db.execute(
                        select(ArticleSeoEnrichment).where(ArticleSeoEnrichment.id == "seo_2")
                    )
                ).scalar_one()
                seo_2.ready_for_handoff = True
                proj.approved_article_id = "art_2"
                proj.approved_seo_enrichment_id = "seo_2"
                await db.commit()

        swap_task = asyncio.create_task(_swap_article_under_lock())
        await lock_acquired.wait()
        reconcile_task = asyncio.create_task(worker.reconcile_external_jobs())
        await swap_task
        reconciled = await reconcile_task

        assert reconciled == 1
        assert observed_article_ids == ["art_2"]

        async with open_tenant_session("ten_stale", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_stale"))
            ).scalar_one()
            step = (
                await db.execute(
                    select(WorkflowStepRun).where(WorkflowStepRun.id == "wfs_stale_media")
                )
            ).scalar_one()
            assert run.status == "requires_attention"
            assert run.error_code == "media_readiness_failed"
            assert step.status == "requires_attention"


async def test_media_reconciliation_fails_closed_on_preflight_article_mismatch() -> None:
    """Reconciliation rolls back if preflight evaluates a different article_id."""
    base_url = _require_pg17_url()
    async with _isolated_pr6a_db(base_url, "pr6a_mismatch") as sm:
        await _seed_approved_project_run(sm, tenant_id="ten_mismatch", run_id="wfr_mismatch")
        async with open_tenant_session("ten_mismatch", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_mismatch"))
            ).scalar_one()
            run.status = "waiting_external"
            run.current_step_key = "media_readiness"
            disp = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_mismatch")
                )
            ).scalar_one()
            disp.status = "parked"
            db.add(
                WorkflowStepRun(
                    id="wfs_mismatch",
                    tenant_id="ten_mismatch",
                    run_id="wfr_mismatch",
                    step_key="media_readiness",
                    attempt=1,
                    status="waiting_external",
                )
            )
            await db.commit()

        async def _stale_preflight(db: AsyncSession, *, tenant_id: str, project_id: str):
            del db
            return WordPressPreflightReport(
                ok=True,
                project_id=project_id,
                site_id="site_1",
                tenant_id=tenant_id,
                article_id="art_stale_other",
                language="fa",
            )

        preflight_svc = AsyncMock()
        preflight_svc.run_preflight = _stale_preflight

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
            worker_id="coord-mismatch",
            wakeup_bus=AsyncMock(),
            graph_deps_factory=_deps_factory,
        )

        assert await worker.reconcile_external_jobs() == 0
        async with open_tenant_session("ten_mismatch", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_mismatch"))
            ).scalar_one()
            assert run.status == "waiting_external"


async def test_media_reconciliation_fails_closed_when_article_absent_or_report_none() -> None:
    """Fail closed when approved_article_id is None or preflight returns article_id=None."""
    base_url = _require_pg17_url()
    async with _isolated_pr6a_db(base_url, "pr6a_null_art") as sm:
        await _seed_approved_project_run(sm, tenant_id="ten_null", run_id="wfr_null")
        async with open_tenant_session("ten_null", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_null"))
            ).scalar_one()
            run.status = "waiting_external"
            run.current_step_key = "media_readiness"
            disp = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_null")
                )
            ).scalar_one()
            disp.status = "parked"
            db.add(
                WorkflowStepRun(
                    id="wfs_null",
                    tenant_id="ten_null",
                    run_id="wfr_null",
                    step_key="media_readiness",
                    attempt=1,
                    status="waiting_external",
                )
            )
            await db.commit()

        async def _none_article_preflight(db: AsyncSession, *, tenant_id: str, project_id: str):
            del db
            return WordPressPreflightReport(
                ok=True,
                project_id=project_id,
                site_id="site_1",
                tenant_id=tenant_id,
                article_id=None,
                language="fa",
            )

        preflight_svc = AsyncMock()
        preflight_svc.run_preflight = _none_article_preflight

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

        wakeup_bus = AsyncMock()
        worker = WorkflowCoordinatorWorker(
            settings=Settings(cp07_workflows_enabled=True),
            session_factory=sm,
            worker_id="coord-null-art",
            wakeup_bus=wakeup_bus,
            graph_deps_factory=_deps_factory,
        )

        # Case 1: project has approved_article_id, but preflight returns article_id=None
        assert await worker.reconcile_external_jobs() == 0
        wakeup_bus.publish_wakeup.assert_not_called()

        # Case 2: project has approved_article_id=None
        async with open_tenant_session("ten_null", session_factory=sm) as db:
            proj = (
                await db.execute(select(ContentProject).where(ContentProject.id == "proj_1"))
            ).scalar_one()
            proj.approved_article_id = None
            proj.approved_seo_enrichment_id = None
            await db.commit()

        assert await worker.reconcile_external_jobs() == 0
        wakeup_bus.publish_wakeup.assert_not_called()

        async with open_tenant_session("ten_null", session_factory=sm) as db:
            run = (
                await db.execute(select(WorkflowRun).where(WorkflowRun.id == "wfr_null"))
            ).scalar_one()
            disp = (
                await db.execute(
                    select(WorkflowDispatch).where(WorkflowDispatch.run_id == "wfr_null")
                )
            ).scalar_one()
            assert run.status == "waiting_external"
            assert disp.status == "parked"
