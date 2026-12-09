"""Async PostgreSQL-backed Workflow Coordinator worker using LangGraph 1.0.5."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from icpe.config import Settings, get_settings
from icpe.db.media_models import MediaAsset, WordPressMediaMapping
from icpe.db.models import Article, ContentProject
from icpe.db.session import get_session_factory, open_tenant_session
from icpe.db.workflow_models import WorkflowRun
from icpe.db.wp_models import WordPressSyncJob
from icpe.repositories.media import extract_media_asset_usages
from icpe.repositories.workflows import WorkflowRepository
from icpe.services.workflow_service import WorkflowService
from icpe.services.wp_wakeup import WordPressWakeupBus
from icpe.workflows.checkpointer import (
    CheckpointCorruptionError,
    TenantPostgresCheckpointSaver,
)
from icpe.workflows.v1_graph import (
    AmbiguousExternalWriteError,
    ApprovalTargetConflictError,
    ContentWorkflowState,
    ExternalDependencyFailedError,
    StaleFencingTokenError,
    V1GraphDeps,
    WaitingExternalError,
    build_default_v1_graph_deps,
    compile_v1_content_graph,
)

logger = logging.getLogger(__name__)

WORKFLOW_WAKEUP_CHANNEL = "icpe:workflow:wakeup"


class WorkflowCoordinatorWorker:
    """Supervises LangGraph workflow execution with PG17 leasing, fencing, and reconciliation."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        worker_id: str | None = None,
        lease_seconds: int = 120,
        heartbeat_seconds: float = 30.0,
        poll_interval_seconds: float = 15.0,
        reconcile_interval_seconds: float = 60.0,
        max_retries: int = 3,
        wakeup_bus: WordPressWakeupBus | None = None,
        graph_deps_factory: Callable[[async_sessionmaker[AsyncSession]], V1GraphDeps] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._session_factory = session_factory or get_session_factory()
        self.worker_id = worker_id or f"wf-coord-{uuid.uuid4().hex[:12]}"
        self.lease_seconds = lease_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.reconcile_interval_seconds = reconcile_interval_seconds
        self.max_retries = max_retries
        self._wakeup_bus = wakeup_bus or WordPressWakeupBus(channel=WORKFLOW_WAKEUP_CHANNEL)
        self._wf_repo = WorkflowRepository()
        self._wf_svc = WorkflowService(workflow_repo=self._wf_repo)
        self._graph_deps_factory = graph_deps_factory or build_default_v1_graph_deps
        self._stopping = False
        self._in_flight: set[asyncio.Task[bool]] = set()

    def request_shutdown(self) -> None:
        self._stopping = True

    async def _heartbeat_loop(
        self,
        *,
        tenant_id: str,
        run_id: str,
        fencing_token: int,
    ) -> None:
        while not self._stopping:
            await asyncio.sleep(self.heartbeat_seconds)
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                renewed = await self._wf_repo.renew_lease(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    worker_id=self.worker_id,
                    fencing_token=fencing_token,
                    lease_seconds=self.lease_seconds,
                )
                await db.commit()
                if not renewed:
                    logger.warning(
                        "Heartbeat lost fencing for run=%s worker=%s token=%s",
                        run_id,
                        self.worker_id,
                        fencing_token,
                    )
                    return

    async def execute_run(self, *, tenant_id: str, run_id: str) -> bool:
        """Claim and advance one workflow run until completion, interrupt, park, or failure."""
        if not self._settings.cp07_workflows_enabled:
            return False

        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            run = await self._wf_repo.claim_run_for_tenant(
                db,
                tenant_id=tenant_id,
                run_id=run_id,
                worker_id=self.worker_id,
                lease_seconds=self.lease_seconds,
            )
            if run is None:
                await db.rollback()
                return False
            project_id = run.project_id
            site_id = run.site_id
            fencing_token = run.fencing_token
            attempt_count = run.attempt_count
            current_step = run.current_step_key
            await self._wf_repo.append_event(
                db,
                tenant_id=tenant_id,
                run_id=run_id,
                step_key=current_step,
                event_type="workflow.run.claimed",
                actor_type="system",
                actor_id=self.worker_id,
                details_json={"fencing_token": fencing_token},
            )
            await db.commit()

        heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(tenant_id=tenant_id, run_id=run_id, fencing_token=fencing_token)
        )
        try:
            checkpointer = TenantPostgresCheckpointSaver(
                session_factory=self._session_factory,
                tenant_id=tenant_id,
                run_id=run_id,
            )
            deps = self._graph_deps_factory(self._session_factory)
            graph = compile_v1_content_graph(deps=deps, checkpointer=checkpointer)
            config: RunnableConfig = {
                "configurable": {
                    "thread_id": f"{tenant_id}:{run_id}",
                    "checkpoint_ns": "",
                }
            }

            existing_tuple = await checkpointer.aget_tuple(config)
            if existing_tuple is not None:
                await graph.aupdate_state(
                    config,
                    {"worker_id": self.worker_id, "fencing_token": fencing_token},
                )
                snapshot = await graph.aget_state(config)
                has_interrupts = any(
                    getattr(task, "interrupts", None) for task in (snapshot.tasks or ())
                )
                graph_input: Any = (
                    Command(resume={"resumed_at": datetime.now(UTC).isoformat()})
                    if has_interrupts
                    else None
                )
            else:
                graph_input = ContentWorkflowState(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    project_id=project_id,
                    site_id=site_id,
                    worker_id=self.worker_id,
                    fencing_token=fencing_token,
                )

            result = await graph.ainvoke(graph_input, config=config)

            if isinstance(result, dict) and "__interrupt__" in result:
                # Approval gate interrupted: keep waiting_approval and release worker lease
                async with open_tenant_session(
                    tenant_id, session_factory=self._session_factory
                ) as db:
                    await self._wf_repo.fenced_update_run(
                        db,
                        tenant_id=tenant_id,
                        run_id=run_id,
                        worker_id=self.worker_id,
                        fencing_token=fencing_token,
                        status="waiting_approval",
                        release_lease=True,
                        dispatch_status="parked",
                    )
                    await db.commit()
                return True

            # Graph reached END cleanly
            now = datetime.now(UTC)
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                updated = await self._wf_repo.fenced_update_run(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    worker_id=self.worker_id,
                    fencing_token=fencing_token,
                    status="completed",
                    finished_at=now,
                    release_lease=True,
                    dispatch_status="completed",
                )
                if updated:
                    await self._wf_repo.append_event(
                        db,
                        tenant_id=tenant_id,
                        run_id=run_id,
                        step_key="wp_draft_create",
                        event_type="workflow.run.completed",
                        actor_type="system",
                        actor_id=self.worker_id,
                        details_json={"fencing_token": fencing_token},
                    )
                await db.commit()
            return True

        except StaleFencingTokenError as exc:
            logger.warning("Aborting stale workflow execution run=%s: %s", run_id, exc)
            return False

        except WaitingExternalError as exc:
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                updated = await self._wf_repo.fenced_update_run(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    worker_id=self.worker_id,
                    fencing_token=fencing_token,
                    status="waiting_external",
                    current_step_key=exc.step_key,
                    release_lease=True,
                    dispatch_status="parked",
                )
                if updated:
                    steps = await self._wf_repo.list_step_runs_for_run(
                        db, tenant_id=tenant_id, run_id=run_id
                    )
                    matching = [s for s in steps if s.step_key == exc.step_key]
                    if matching:
                        matching[-1].status = "waiting_external"
                        if exc.external_job_id:
                            matching[-1].domain_job_id = exc.external_job_id
                    await self._wf_repo.append_event(
                        db,
                        tenant_id=tenant_id,
                        run_id=run_id,
                        step_key=exc.step_key,
                        event_type="workflow.run.waiting_external",
                        actor_type="system",
                        actor_id=self.worker_id,
                        details_json={"external_job_id": exc.external_job_id},
                    )
                await db.commit()
            return True

        except ApprovalTargetConflictError as exc:
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                updated = await self._wf_repo.fenced_update_run(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    worker_id=self.worker_id,
                    fencing_token=fencing_token,
                    status="requires_attention",
                    error_code="approval_target_conflict",
                    error_message=str(exc)[:500],
                    release_lease=True,
                    dispatch_status="parked",
                )
                if not updated:
                    logger.warning(
                        "Lost fencing before recording approval conflict "
                        "for run=%s worker=%s token=%s",
                        run_id,
                        self.worker_id,
                        fencing_token,
                    )
                    await db.rollback()
                    return False
                steps = await self._wf_repo.list_step_runs_for_run(
                    db, tenant_id=tenant_id, run_id=run_id
                )
                active_steps = [s for s in steps if s.status in ("running", "pending")]
                if active_steps:
                    active_steps[-1].status = "requires_attention"
                    active_steps[-1].error_code = "approval_target_conflict"
                    active_steps[-1].finished_at = datetime.now(UTC)
                await self._wf_repo.append_event(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_key=current_step,
                    event_type="workflow.run.approval_conflict",
                    actor_type="system",
                    actor_id=self.worker_id,
                    details_json={"error_code": "approval_target_conflict"},
                )
                await db.commit()
            return True

        except CheckpointCorruptionError as exc:
            logger.error("Checkpoint corruption for run=%s: %s", run_id, exc)
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                updated = await self._wf_repo.fenced_update_run(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    worker_id=self.worker_id,
                    fencing_token=fencing_token,
                    status="requires_attention",
                    error_code="checkpoint_corrupted",
                    error_message=str(exc)[:500],
                    release_lease=True,
                    dispatch_status="cancelled",
                )
                if not updated:
                    await db.rollback()
                    return False
                steps = await self._wf_repo.list_step_runs_for_update(
                    db, tenant_id=tenant_id, run_id=run_id
                )
                active_steps = [
                    s for s in steps if s.status in ("running", "pending", "waiting_external")
                ]
                if active_steps:
                    active_steps[-1].status = "requires_attention"
                    active_steps[-1].error_code = "checkpoint_corrupted"
                    active_steps[-1].finished_at = datetime.now(UTC)
                await self._wf_repo.append_event(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_key=current_step,
                    event_type="workflow.run.checkpoint_corrupted",
                    actor_type="system",
                    actor_id=self.worker_id,
                    details_json={"error_code": "checkpoint_corrupted"},
                )
                await db.commit()
            return True

        except ExternalDependencyFailedError as exc:
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                updated = await self._wf_repo.fenced_update_run(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    worker_id=self.worker_id,
                    fencing_token=fencing_token,
                    status="requires_attention",
                    error_code=exc.error_code,
                    error_message=str(exc)[:500],
                    release_lease=True,
                    dispatch_status="cancelled",
                )
                if not updated:
                    await db.rollback()
                    return False
                steps = await self._wf_repo.list_step_runs_for_update(
                    db, tenant_id=tenant_id, run_id=run_id
                )
                matching = [s for s in steps if s.step_key == exc.step_key]
                if matching:
                    matching[-1].status = "requires_attention"
                    matching[-1].error_code = exc.error_code
                    if exc.external_job_id:
                        matching[-1].domain_job_id = exc.external_job_id
                    matching[-1].finished_at = datetime.now(UTC)
                await self._wf_repo.append_event(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_key=exc.step_key,
                    event_type="workflow.run.external_failed",
                    actor_type="system",
                    actor_id=self.worker_id,
                    details_json={
                        "error_code": exc.error_code,
                        "external_job_id": exc.external_job_id,
                    },
                )
                await db.commit()
            return True

        except AmbiguousExternalWriteError as exc:
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                await self._wf_repo.fenced_update_run(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    worker_id=self.worker_id,
                    fencing_token=fencing_token,
                    status="requires_attention",
                    error_code="ambiguous_external_write",
                    error_message=str(exc)[:500],
                    release_lease=True,
                    dispatch_status="parked",
                )
                await self._wf_repo.append_event(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_key=current_step,
                    event_type="workflow.run.requires_attention",
                    actor_type="system",
                    actor_id=self.worker_id,
                    details_json={"error_code": "ambiguous_external_write"},
                )
                await db.commit()
            return True

        except Exception as exc:
            logger.exception("Workflow execution error for run=%s: %s", run_id, exc)
            now = datetime.now(UTC)
            next_attempt = attempt_count + 1
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                if next_attempt <= self.max_retries:
                    backoff_s = min(300, 5 * (2 ** (next_attempt - 1)))
                    retry_at = now + timedelta(seconds=backoff_s)
                    await self._wf_repo.fenced_update_run(
                        db,
                        tenant_id=tenant_id,
                        run_id=run_id,
                        worker_id=self.worker_id,
                        fencing_token=fencing_token,
                        status="retry_scheduled",
                        error_code="transient_step_error",
                        error_message=str(exc)[:500],
                        attempt_count=next_attempt,
                        next_retry_at=retry_at,
                        release_lease=True,
                        dispatch_status="queued",
                        dispatch_available_at=retry_at,
                    )
                else:
                    await self._wf_repo.fenced_update_run(
                        db,
                        tenant_id=tenant_id,
                        run_id=run_id,
                        worker_id=self.worker_id,
                        fencing_token=fencing_token,
                        status="failed",
                        error_code="max_retries_exceeded",
                        error_message=str(exc)[:500],
                        attempt_count=next_attempt,
                        finished_at=now,
                        release_lease=True,
                        dispatch_status="failed",
                    )
                await self._wf_repo.append_event(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_key=current_step,
                    event_type="workflow.run.error",
                    actor_type="system",
                    actor_id=self.worker_id,
                    details_json={
                        "attempt_count": next_attempt,
                        "will_retry": next_attempt <= self.max_retries,
                    },
                )
                await db.commit()
            return True

        finally:
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task

    async def process_once(self) -> int:
        """Poll `workflow_dispatch` and execute due runs."""
        if not self._settings.cp07_workflows_enabled:
            return 0

        async with self._session_factory() as db:
            candidates = await self._wf_repo.fetch_due_dispatch_candidates(db, limit=10)

        processed = 0
        for run_id, tenant_id in candidates:
            if self._stopping:
                break
            if await self.execute_run(tenant_id=tenant_id, run_id=run_id):
                processed += 1
        return processed

    async def reconcile_once(self) -> tuple[int, int]:
        """Reconcile expired leases and expired approval requests."""
        if not self._settings.cp07_workflows_enabled:
            return 0, 0

        leases_reconciled = 0
        approvals_expired = 0
        async with self._session_factory() as db:
            stale = await self._wf_repo.fetch_stale_dispatch_candidates(db, limit=25)
            tenants = await self._wf_repo.list_active_dispatch_tenants(db, limit=100)

        for run_id, tenant_id in stale:
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                new_status = await self._wf_repo.reconcile_expired_lease_for_tenant(
                    db, tenant_id=tenant_id, run_id=run_id, max_retries=self.max_retries
                )
                await db.commit()
                if new_status is not None:
                    leases_reconciled += 1

        for tenant_id in tenants:
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                expired_ids = await self._wf_svc.reconcile_expired_approvals(
                    db, tenant_id=tenant_id
                )
                await db.commit()
                approvals_expired += len(expired_ids)

        await self.reconcile_external_jobs(tenants=tenants)
        return leases_reconciled, approvals_expired

    async def reconcile_external_jobs(self, *, tenants: list[str] | None = None) -> int:
        """Reconcile `waiting_external` runs against WordPressSyncJob & Media readiness."""
        if not self._settings.cp07_workflows_enabled:
            return 0

        if tenants is None:
            async with self._session_factory() as db:
                tenants = await self._wf_repo.list_active_dispatch_tenants(db, limit=100)

        reconciled = 0
        deps = self._graph_deps_factory(self._session_factory)
        for tenant_id in tenants:
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                candidates = (
                    await db.execute(
                        select(
                            WorkflowRun.id,
                            WorkflowRun.project_id,
                            WorkflowRun.site_id,
                            WorkflowRun.current_step_key,
                        )
                        .where(
                            WorkflowRun.tenant_id == tenant_id,
                            WorkflowRun.status == "waiting_external",
                        )
                        .order_by(WorkflowRun.updated_at.asc(), WorkflowRun.id.asc())
                        .limit(50)
                    )
                ).all()

            for run_id, project_id, site_id, step_key in candidates:
                if self._stopping:
                    return reconciled
                if (
                    step_key == "wp_draft_create"
                    and await self._reconcile_wp_draft_create(
                        tenant_id=tenant_id,
                        run_id=run_id,
                        project_id=project_id,
                    )
                ) or (
                    step_key == "media_readiness"
                    and await self._reconcile_media_readiness(
                        deps=deps,
                        tenant_id=tenant_id,
                        run_id=run_id,
                        project_id=project_id,
                        site_id=site_id,
                    )
                ):
                    reconciled += 1
        return reconciled

    async def _reconcile_wp_draft_create(
        self,
        *,
        tenant_id: str,
        run_id: str,
        project_id: str,
    ) -> bool:
        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            steps = await self._wf_repo.list_step_runs_for_run(
                db, tenant_id=tenant_id, run_id=run_id
            )
            matching = [s for s in steps if s.step_key == "wp_draft_create"]
            domain_job_id = matching[-1].domain_job_id if matching else None
            if not domain_job_id:
                return False

        now = datetime.now(UTC)
        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            await self._wf_repo.set_lock_timeout(db, timeout_ms=5000)
            # Canonical lock order: ContentProject -> WordPressSyncJob -> WorkflowRun
            # -> WorkflowStepRun (id ASC) -> WorkflowDispatch
            await db.execute(
                select(ContentProject)
                .where(ContentProject.id == project_id, ContentProject.tenant_id == tenant_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            wp_job = (
                await db.execute(
                    select(WordPressSyncJob)
                    .where(
                        WordPressSyncJob.id == domain_job_id,
                        WordPressSyncJob.tenant_id == tenant_id,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if wp_job is None or wp_job.status in ("queued", "running", "retry_scheduled"):
                await db.rollback()
                return False

            run = await self._wf_repo.get_run_for_update(db, tenant_id=tenant_id, run_id=run_id)
            locked_steps = await self._wf_repo.list_step_runs_for_update(
                db, tenant_id=tenant_id, run_id=run_id
            )
            dispatch = await self._wf_repo.get_dispatch_for_update(
                db, tenant_id=tenant_id, run_id=run_id
            )

            step = next(
                (s for s in reversed(locked_steps) if s.step_key == "wp_draft_create"), None
            )
            if (
                run is None
                or run.status != "waiting_external"
                or run.current_step_key != "wp_draft_create"
                or step is None
                or step.status != "waiting_external"
            ):
                await db.rollback()
                return False

            if wp_job.status == "completed":
                step.status = "completed"
                step.finished_at = now
                run.status = "completed"
                run.finished_at = now
                run.version += 1
                if dispatch is not None:
                    dispatch.status = "completed"
                event_type = "workflow.run.completed"
            elif wp_job.status in ("partial_failure", "requires_attention", "preflight_failed"):
                err_code = f"wp_sync_{wp_job.status}"
                step.status = "requires_attention"
                step.error_code = err_code
                step.finished_at = now
                run.status = "requires_attention"
                run.error_code = err_code
                run.error_message = (
                    wp_job.error_message or f"WordPressSyncJob ended in '{wp_job.status}'"
                )[:500]
                run.version += 1
                if dispatch is not None:
                    dispatch.status = "cancelled"
                event_type = "workflow.run.requires_attention"
            elif wp_job.status == "failed":
                err_code = wp_job.error_code or "wp_sync_failed"
                step.status = "failed"
                step.error_code = err_code
                step.finished_at = now
                run.status = "failed"
                run.error_code = err_code
                run.error_message = (wp_job.error_message or "WordPressSyncJob failed")[:500]
                run.finished_at = now
                run.version += 1
                if dispatch is not None:
                    dispatch.status = "cancelled"
                event_type = "workflow.run.failed"
            else:  # cancelled
                step.status = "cancelled"
                step.finished_at = now
                run.status = "cancelled"
                run.finished_at = now
                run.version += 1
                if dispatch is not None:
                    dispatch.status = "cancelled"
                event_type = "workflow.run.cancelled"

            await self._wf_repo.append_event(
                db,
                tenant_id=tenant_id,
                run_id=run_id,
                step_key="wp_draft_create",
                event_type=event_type,
                actor_type="system",
                actor_id=self.worker_id,
                details_json={"wp_sync_job_id": wp_job.id, "wp_job_status": wp_job.status},
            )
            await db.commit()
            return True

    async def _reconcile_media_readiness(
        self,
        *,
        deps: V1GraphDeps,
        tenant_id: str,
        run_id: str,
        project_id: str,
        site_id: str,
    ) -> bool:
        now = datetime.now(UTC)
        should_wakeup = False
        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            await self._wf_repo.set_lock_timeout(db, timeout_ms=5000)
            # Canonical lock order: ContentProject -> Article -> MediaAsset (id ASC)
            # -> WordPressMediaMapping (id ASC) -> WorkflowRun -> WorkflowStepRun (id ASC)
            # -> WorkflowDispatch
            locked_proj = (
                await db.execute(
                    select(ContentProject)
                    .where(ContentProject.id == project_id, ContentProject.tenant_id == tenant_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if locked_proj is None:
                await db.rollback()
                return False

            media_ids: list[str] = []
            if locked_proj.approved_article_id:
                locked_article = (
                    await db.execute(
                        select(Article)
                        .where(
                            Article.id == locked_proj.approved_article_id,
                            Article.project_id == project_id,
                            Article.tenant_id == tenant_id,
                        )
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one_or_none()
                if locked_article is None:
                    await db.rollback()
                    return False
                if isinstance(locked_article.blocks_json, list):
                    media_ids = sorted(
                        {mid for _, mid in extract_media_asset_usages(locked_article.blocks_json)}
                    )

            locked_assets: list[MediaAsset] = []
            locked_mappings: list[WordPressMediaMapping] = []
            if media_ids:
                locked_assets = list(
                    (
                        await db.execute(
                            select(MediaAsset)
                            .where(MediaAsset.tenant_id == tenant_id, MediaAsset.id.in_(media_ids))
                            .order_by(MediaAsset.id.asc())
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    )
                    .scalars()
                    .all()
                )
                locked_mappings = list(
                    (
                        await db.execute(
                            select(WordPressMediaMapping)
                            .where(
                                WordPressMediaMapping.tenant_id == tenant_id,
                                WordPressMediaMapping.site_id == site_id,
                                WordPressMediaMapping.media_asset_id.in_(media_ids),
                            )
                            .order_by(WordPressMediaMapping.id.asc())
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    )
                    .scalars()
                    .all()
                )

            run = await self._wf_repo.get_run_for_update(db, tenant_id=tenant_id, run_id=run_id)
            locked_steps = await self._wf_repo.list_step_runs_for_update(
                db, tenant_id=tenant_id, run_id=run_id
            )
            dispatch = await self._wf_repo.get_dispatch_for_update(
                db, tenant_id=tenant_id, run_id=run_id
            )

            step = next(
                (s for s in reversed(locked_steps) if s.step_key == "media_readiness"), None
            )
            if (
                run is None
                or run.status != "waiting_external"
                or run.current_step_key != "media_readiness"
                or step is None
                or step.status != "waiting_external"
            ):
                await db.rollback()
                return False

            report = await deps.preflight_svc.run_preflight(
                db, tenant_id=tenant_id, project_id=project_id
            )
            if (
                report.article_id is not None
                and report.article_id != locked_proj.approved_article_id
            ):
                await db.rollback()
                return False

            terminal_codes = {
                "wp_media_requires_attention",
                "media_asset_not_found",
                "wp_media_upload_unsupported",
            }
            has_failed_asset = any(a.status == "failed" for a in locked_assets)
            has_failed_mapping = any(m.sync_status == "failed" for m in locked_mappings)
            terminal_issue = next(
                (e for e in report.blocking_errors if e.code in terminal_codes), None
            )
            if terminal_issue is not None or has_failed_asset or has_failed_mapping:
                err_code = (
                    terminal_issue.code if terminal_issue is not None else "media_readiness_failed"
                )
                step.status = "requires_attention"
                step.error_code = err_code
                step.finished_at = now
                run.status = "requires_attention"
                run.error_code = err_code
                run.error_message = (
                    terminal_issue.message
                    if terminal_issue is not None
                    else "Media processing or WordPress media sync failed."
                )[:500]
                run.version += 1
                if dispatch is not None:
                    dispatch.status = "cancelled"
                await self._wf_repo.append_event(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_key="media_readiness",
                    event_type="workflow.run.requires_attention",
                    actor_type="system",
                    actor_id=self.worker_id,
                    details_json={"error_code": err_code},
                )
                await db.commit()
                return True

            still_pending = any(
                e.code in ("media_asset_not_ready", "media_not_synced_to_wordpress")
                or ("media" in e.code.lower() and "processing" in e.code.lower())
                for e in report.blocking_errors
            )
            if still_pending:
                await db.rollback()
                return False

            # Mandatory Correction 1: keep step in resumable non-terminal state ('pending');
            # media_readiness_node marks it 'completed' only after authoritative graph execution.
            step.status = "pending"
            run.status = "queued"
            run.version += 1
            await self._wf_repo.upsert_dispatch_queued(
                db, run_id=run_id, tenant_id=tenant_id, available_at=now
            )
            await self._wf_repo.append_event(
                db,
                tenant_id=tenant_id,
                run_id=run_id,
                step_key="media_readiness",
                event_type="workflow.run.external_ready",
                actor_type="system",
                actor_id=self.worker_id,
                details_json={"media_count": len(media_ids)},
            )
            await db.commit()
            should_wakeup = True

        if should_wakeup:
            await self._wakeup_bus.publish_wakeup(job_id=run_id, tenant_id=tenant_id)
        return True

    async def _wakeup_listener(self) -> None:
        while not self._stopping:
            try:
                async for run_id, tenant_id in self._wakeup_bus.listen_wakeups():
                    if self._stopping:
                        return
                    if not self._settings.cp07_workflows_enabled:
                        continue
                    task = asyncio.create_task(self.execute_run(tenant_id=tenant_id, run_id=run_id))
                    self._in_flight.add(task)
                    task.add_done_callback(self._in_flight.discard)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.debug("Workflow wakeup listener fallback active: %s", exc)
                await asyncio.sleep(5.0)

    async def _reconcile_loop(self) -> None:
        while not self._stopping:
            await asyncio.sleep(self.reconcile_interval_seconds)
            if self._stopping:
                return
            try:
                await self.reconcile_once()
            except Exception as exc:
                logger.warning("Workflow reconciliation error: %s", exc)

    async def run_forever(self, *, drain_timeout_seconds: float = 30.0) -> None:
        """Run polling, Redis wakeup listener, and reconciliation until shutdown."""
        self._stopping = False
        wakeup_task = asyncio.create_task(self._wakeup_listener())
        reconcile_task = asyncio.create_task(self._reconcile_loop())
        try:
            while not self._stopping:
                try:
                    await self.process_once()
                except Exception as exc:
                    logger.warning("Workflow coordinator poll error: %s", exc)
                await asyncio.sleep(self.poll_interval_seconds)
        finally:
            self._stopping = True
            wakeup_task.cancel()
            reconcile_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await wakeup_task
            with contextlib.suppress(asyncio.CancelledError):
                await reconcile_task
            if self._in_flight:
                done, pending = await asyncio.wait(self._in_flight, timeout=drain_timeout_seconds)
                del done
                for task in pending:
                    task.cancel()
