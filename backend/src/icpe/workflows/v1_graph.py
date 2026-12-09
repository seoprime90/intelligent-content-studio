"""Curated V1 LangGraph content-production workflow (`content_v1_keyword_to_wp_draft`)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from icpe.config import get_settings
from icpe.db.models import (
    ContentProjectKeyword,
)
from icpe.db.session import open_tenant_session
from icpe.db.workflow_models import WorkflowApprovalRequest
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.base import ValidationConflictError
from icpe.repositories.media import MediaRepository
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.seo import SeoEnrichmentRepository, TrustedSourceRepository
from icpe.repositories.sites import SiteRepository
from icpe.repositories.workflows import WorkflowRepository
from icpe.repositories.wp_capabilities import WordPressCapabilityRepository
from icpe.repositories.wp_media import WordPressMediaRepository
from icpe.repositories.wp_sync import WordPressSyncRepository
from icpe.security.secrets import CredentialVault
from icpe.services.workflow_approval_service import WorkflowApprovalService
from icpe.services.wp_preflight_service import WpPreflightService
from icpe.services.wp_publish_service import WpPublishService
from icpe.services.wp_wakeup import WordPressWakeupBus
from icpe.workflows.checkpointer import TenantPostgresCheckpointSaver


class StaleFencingTokenError(RuntimeError):
    """Raised when a worker loses its fencing token during graph execution."""


class WaitingExternalError(RuntimeError):
    """Raised when a workflow step must park in `waiting_external` and release DB locks."""

    def __init__(self, step_key: str, reason: str, external_job_id: str | None = None) -> None:
        super().__init__(reason)
        self.step_key = step_key
        self.reason = reason
        self.external_job_id = external_job_id


class AmbiguousExternalWriteError(RuntimeError):
    """Raised when an external write outcome is ambiguous and requires operator attention."""


class ApprovalTargetConflictError(RuntimeError):
    """Raised when another workflow run already owns a pending approval for the target."""


class ExternalDependencyFailedError(RuntimeError):
    """Raised when an external dependency reaches a terminal failure or attention state."""

    def __init__(
        self,
        step_key: str,
        *,
        error_code: str,
        message: str,
        external_job_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.step_key = step_key
        self.error_code = error_code
        self.external_job_id = external_job_id


class ContentWorkflowState(TypedDict, total=False):
    """Minimal LangGraph state: IDs, versions, cursors, and bounded error codes only."""

    tenant_id: str
    run_id: str
    project_id: str
    site_id: str
    worker_id: str
    fencing_token: int
    brief_id: str | None
    brief_version: int | None
    article_id: str | None
    article_version: int | None
    seo_enrichment_id: str | None
    seo_version: int | None
    wp_sync_job_id: str | None
    current_step_key: str
    error_code: str | None


@dataclass(frozen=True, slots=True)
class V1GraphDeps:
    """Dependencies injected into V1 graph nodes."""

    session_factory: async_sessionmaker[AsyncSession]
    wf_repo: WorkflowRepository
    wf_approval_svc: WorkflowApprovalService
    project_repo: ContentProjectRepository
    article_repo: ArticleRepository
    seo_repo: SeoEnrichmentRepository
    preflight_svc: WpPreflightService
    wp_publish_svc: WpPublishService


def build_default_v1_graph_deps(
    session_factory: async_sessionmaker[AsyncSession],
) -> V1GraphDeps:
    project_repo = ContentProjectRepository()
    article_repo = ArticleRepository()
    seo_repo = SeoEnrichmentRepository()
    settings = get_settings()
    allow_ephemeral = settings.icpe_env != "production"
    vault = CredentialVault(
        key=settings.icpe_credential_encryption_key,
        fallback_seed="icpe-dev-ephemeral-vault" if allow_ephemeral else "",
        allow_ephemeral=allow_ephemeral,
    )
    site_repo = SiteRepository(vault)
    cap_repo = WordPressCapabilityRepository()
    sync_repo = WordPressSyncRepository()
    preflight_svc = WpPreflightService(
        project_repo=project_repo,
        article_repo=article_repo,
        seo_repo=seo_repo,
        trusted_source_repo=TrustedSourceRepository(),
        site_repo=site_repo,
        capability_repo=cap_repo,
        media_repo=MediaRepository(),
        wp_media_repo=WordPressMediaRepository(),
    )
    wp_publish_svc = WpPublishService(
        project_repo=project_repo,
        article_repo=article_repo,
        site_repo=site_repo,
        sync_repo=sync_repo,
        preflight_service=preflight_svc,
        wakeup_bus=WordPressWakeupBus(),
    )
    wf_repo = WorkflowRepository()
    wf_approval_svc = WorkflowApprovalService(
        workflow_repo=wf_repo,
        project_repo=project_repo,
        article_repo=article_repo,
        seo_repo=seo_repo,
        preflight_svc=preflight_svc,
    )
    return V1GraphDeps(
        session_factory=session_factory,
        wf_repo=wf_repo,
        wf_approval_svc=wf_approval_svc,
        project_repo=project_repo,
        article_repo=article_repo,
        seo_repo=seo_repo,
        preflight_svc=preflight_svc,
        wp_publish_svc=wp_publish_svc,
    )


async def _record_step_running(
    deps: V1GraphDeps, state: ContentWorkflowState, step_key: str
) -> None:
    tenant_id = state["tenant_id"]
    run_id = state["run_id"]
    worker_id = state["worker_id"]
    fencing_token = state["fencing_token"]
    async with open_tenant_session(tenant_id, session_factory=deps.session_factory) as db:
        ok = await deps.wf_repo.fenced_update_run(
            db,
            tenant_id=tenant_id,
            run_id=run_id,
            worker_id=worker_id,
            fencing_token=fencing_token,
            status="running",
            current_step_key=step_key,
        )
        if not ok:
            raise StaleFencingTokenError(f"Lost fencing token {fencing_token} at step '{step_key}'")
        steps = await deps.wf_repo.list_step_runs_for_run(db, tenant_id=tenant_id, run_id=run_id)
        existing = [s for s in steps if s.step_key == step_key]
        if not existing:
            step = await deps.wf_repo.create_step_run(
                db, tenant_id=tenant_id, run_id=run_id, step_key=step_key, status="running"
            )
            step.started_at = datetime.now(UTC)
        elif existing[-1].status in ("pending", "retry_scheduled", "waiting_external"):
            existing[-1].status = "running"
            existing[-1].started_at = existing[-1].started_at or datetime.now(UTC)
        await db.commit()


async def _record_step_completed(
    deps: V1GraphDeps,
    state: ContentWorkflowState,
    step_key: str,
    output_ref: dict[str, Any] | None = None,
) -> None:
    tenant_id = state["tenant_id"]
    run_id = state["run_id"]
    worker_id = state["worker_id"]
    fencing_token = state["fencing_token"]
    async with open_tenant_session(tenant_id, session_factory=deps.session_factory) as db:
        ok = await deps.wf_repo.fenced_update_run(
            db,
            tenant_id=tenant_id,
            run_id=run_id,
            worker_id=worker_id,
            fencing_token=fencing_token,
            status="running",
            current_step_key=step_key,
        )
        if not ok:
            raise StaleFencingTokenError(
                f"Lost fencing token {fencing_token} completing step '{step_key}'"
            )
        steps = await deps.wf_repo.list_step_runs_for_run(db, tenant_id=tenant_id, run_id=run_id)
        matching = [s for s in steps if s.step_key == step_key]
        if matching:
            matching[-1].status = "completed"
            matching[-1].finished_at = datetime.now(UTC)
            if output_ref:
                matching[-1].output_ref_json = output_ref
        await db.commit()


async def _ensure_approval_or_interrupt(
    deps: V1GraphDeps,
    state: ContentWorkflowState,
    *,
    step_key: str,
    target_type: str,
    target_id: str,
    context_hash: str,
) -> None:
    tenant_id = state["tenant_id"]
    run_id = state["run_id"]
    fencing_token = state["fencing_token"]
    async with open_tenant_session(tenant_id, session_factory=deps.session_factory) as db:
        existing = await deps.wf_repo.list_pending_approvals_for_target(
            db, tenant_id=tenant_id, target_type=target_type, target_id=target_id
        )
        other_run_approvals = [a for a in existing if a.run_id != run_id]
        if other_run_approvals:
            raise ApprovalTargetConflictError(
                f"Target ({target_type}, {target_id}) already has a pending approval "
                f"owned by WorkflowRun '{other_run_approvals[0].run_id}'"
            )

        own_approvals = [a for a in existing if a.run_id == run_id]
        if own_approvals:
            if own_approvals[0].approval_context_hash != context_hash:
                raise ApprovalTargetConflictError(
                    f"Pending approval '{own_approvals[0].id}' for WorkflowRun '{run_id}' "
                    "has mismatched context hash"
                )
        else:
            try:
                await deps.wf_approval_svc.create_approval(
                    db,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_key=step_key,
                    target_type=target_type,
                    target_id=target_id,
                    required_role="editor",
                    approval_context_hash=context_hash,
                    project_id=state["project_id"],
                    fencing_token=fencing_token,
                )
            except ValidationConflictError as exc:
                raise ApprovalTargetConflictError(str(exc)) from exc
            await db.commit()
    interrupt({"step_key": step_key, "target_type": target_type, "target_id": target_id})


def compile_v1_content_graph(
    *,
    deps: V1GraphDeps,
    checkpointer: TenantPostgresCheckpointSaver,
) -> Any:
    """Build and compile the curated `content_v1_keyword_to_wp_draft` StateGraph."""

    async def keyword_node(state: ContentWorkflowState) -> ContentWorkflowState:
        await _record_step_running(deps, state, "keyword")
        async with open_tenant_session(
            state["tenant_id"], session_factory=deps.session_factory
        ) as db:
            await deps.project_repo.get_project(
                db, tenant_id=state["tenant_id"], project_id=state["project_id"]
            )
            kw_links = (
                await db.execute(
                    select(ContentProjectKeyword.id).where(
                        ContentProjectKeyword.tenant_id == state["tenant_id"],
                        ContentProjectKeyword.project_id == state["project_id"],
                    )
                )
            ).all()
            if not kw_links:
                raise ValueError(f"ContentProject '{state['project_id']}' has no linked keywords")
        await _record_step_completed(deps, state, "keyword", {"keyword_count": len(kw_links)})
        return {"current_step_key": "keyword"}

    async def brief_node(state: ContentWorkflowState) -> ContentWorkflowState:
        await _record_step_running(deps, state, "brief")
        while True:
            async with open_tenant_session(
                state["tenant_id"], session_factory=deps.session_factory
            ) as db:
                proj = await deps.project_repo.get_project(
                    db, tenant_id=state["tenant_id"], project_id=state["project_id"]
                )
                if proj.approved_brief_id:
                    brief = await deps.project_repo.get_brief(
                        db,
                        tenant_id=state["tenant_id"],
                        project_id=proj.id,
                        brief_id=proj.approved_brief_id,
                    )
                    brief_id, brief_version = brief.id, brief.version
                    break
                briefs = await deps.project_repo.list_briefs_for_projects(
                    db, tenant_id=state["tenant_id"], project_ids=[proj.id]
                )
                pending = [b for b in briefs if b.status == "pending_approval"]
                if not pending:
                    raise ValueError(
                        f"ContentProject '{proj.id}' has no approved or pending_approval brief"
                    )
                target_brief_id = pending[0].id
                target_brief_ver = pending[0].version
            await _ensure_approval_or_interrupt(
                deps,
                state,
                step_key="brief",
                target_type="brief",
                target_id=target_brief_id,
                context_hash=f"brief:{target_brief_id}:v{target_brief_ver}",
            )

        await _record_step_completed(
            deps, state, "brief", {"brief_id": brief_id, "brief_version": brief_version}
        )
        return {
            "current_step_key": "brief",
            "brief_id": brief_id,
            "brief_version": brief_version,
        }

    async def article_node(state: ContentWorkflowState) -> ContentWorkflowState:
        await _record_step_running(deps, state, "article")
        while True:
            async with open_tenant_session(
                state["tenant_id"], session_factory=deps.session_factory
            ) as db:
                proj = await deps.project_repo.get_project(
                    db, tenant_id=state["tenant_id"], project_id=state["project_id"]
                )
                if proj.approved_article_id:
                    art = await deps.article_repo.get_article(
                        db,
                        tenant_id=state["tenant_id"],
                        project_id=proj.id,
                        article_id=proj.approved_article_id,
                    )
                    article_id, article_version = art.id, art.version
                    break
                articles = await deps.article_repo.list_articles(
                    db, tenant_id=state["tenant_id"], project_id=proj.id
                )
                pending = [a for a in articles if a.status == "pending_approval"]
                if not pending:
                    raise ValueError(
                        f"ContentProject '{proj.id}' has no approved or pending_approval article"
                    )
                target_art_id = pending[0].id
                target_art_ver = pending[0].version
            await _ensure_approval_or_interrupt(
                deps,
                state,
                step_key="article",
                target_type="article",
                target_id=target_art_id,
                context_hash=f"article:{target_art_id}:v{target_art_ver}",
            )

        await _record_step_completed(
            deps, state, "article", {"article_id": article_id, "article_version": article_version}
        )
        return {
            "current_step_key": "article",
            "article_id": article_id,
            "article_version": article_version,
        }

    async def seo_node(state: ContentWorkflowState) -> ContentWorkflowState:
        await _record_step_running(deps, state, "seo")
        while True:
            async with open_tenant_session(
                state["tenant_id"], session_factory=deps.session_factory
            ) as db:
                proj = await deps.project_repo.get_project(
                    db, tenant_id=state["tenant_id"], project_id=state["project_id"]
                )
                if not proj.approved_article_id:
                    raise ValueError("Parent article must be approved before SEO step")
                if proj.approved_seo_enrichment_id:
                    seo = await deps.seo_repo.get_enrichment(
                        db,
                        tenant_id=state["tenant_id"],
                        project_id=proj.id,
                        article_id=proj.approved_article_id,
                        seo_id=proj.approved_seo_enrichment_id,
                    )
                    seo_id, seo_version = seo.id, seo.version
                    break
                enrichments = await deps.seo_repo.list_enrichments(
                    db,
                    tenant_id=state["tenant_id"],
                    project_id=proj.id,
                    article_id=proj.approved_article_id,
                )
                pending = [e for e in enrichments if e.status == "pending_approval"]
                if not pending:
                    raise ValueError(
                        f"Article '{proj.approved_article_id}' has no approved or pending SEO"
                    )
                target_seo_id = pending[0].id
                target_seo_ver = pending[0].version
            await _ensure_approval_or_interrupt(
                deps,
                state,
                step_key="seo",
                target_type="seo_enrichment",
                target_id=target_seo_id,
                context_hash=f"seo:{target_seo_id}:v{target_seo_ver}",
            )

        await _record_step_completed(
            deps, state, "seo", {"seo_enrichment_id": seo_id, "seo_version": seo_version}
        )
        return {
            "current_step_key": "seo",
            "seo_enrichment_id": seo_id,
            "seo_version": seo_version,
        }

    async def media_readiness_node(state: ContentWorkflowState) -> ContentWorkflowState:
        await _record_step_running(deps, state, "media_readiness")
        async with open_tenant_session(
            state["tenant_id"], session_factory=deps.session_factory
        ) as db:
            report = await deps.preflight_svc.run_preflight(
                db, tenant_id=state["tenant_id"], project_id=state["project_id"]
            )
        media_attention = [
            e
            for e in report.blocking_errors
            if e.code
            in (
                "wp_media_requires_attention",
                "media_asset_not_found",
                "wp_media_upload_unsupported",
            )
        ]
        if media_attention:
            raise ExternalDependencyFailedError(
                "media_readiness",
                error_code=media_attention[0].code,
                message=media_attention[0].message,
            )
        media_pending = [
            e
            for e in report.blocking_errors
            if e.code in ("media_asset_not_ready", "media_not_synced_to_wordpress")
            or ("media" in e.code.lower() and "processing" in e.code.lower())
        ]
        if media_pending:
            raise WaitingExternalError(
                "media_readiness", "Waiting for media processing/sync jobs to complete"
            )
        await _record_step_completed(deps, state, "media_readiness", {"preflight_ok": report.ok})
        return {"current_step_key": "media_readiness"}

    async def wp_draft_gate_node(state: ContentWorkflowState) -> ContentWorkflowState:
        await _record_step_running(deps, state, "wp_draft_gate")
        while True:
            async with open_tenant_session(
                state["tenant_id"], session_factory=deps.session_factory
            ) as db:
                approved_gate = (
                    await db.execute(
                        select(WorkflowApprovalRequest).where(
                            WorkflowApprovalRequest.tenant_id == state["tenant_id"],
                            WorkflowApprovalRequest.run_id == state["run_id"],
                            WorkflowApprovalRequest.target_type == "wp_draft_gate",
                            WorkflowApprovalRequest.target_id == state["project_id"],
                            WorkflowApprovalRequest.status == "approved",
                        )
                    )
                ).scalar_one_or_none()
                if approved_gate is not None:
                    proj = await deps.project_repo.get_project(
                        db, tenant_id=state["tenant_id"], project_id=state["project_id"]
                    )
                    art = await deps.article_repo.get_article(
                        db,
                        tenant_id=state["tenant_id"],
                        project_id=proj.id,
                        article_id=proj.approved_article_id or "",
                    )
                    seo = await deps.seo_repo.get_enrichment(
                        db,
                        tenant_id=state["tenant_id"],
                        project_id=proj.id,
                        article_id=art.id,
                        seo_id=proj.approved_seo_enrichment_id or "",
                    )
                    expected_ctx = json.dumps(
                        {
                            "article_id": art.id,
                            "article_version": art.version,
                            "seo_enrichment_id": seo.id,
                            "seo_version": seo.version,
                        },
                        sort_keys=True,
                    )
                    if approved_gate.approval_context_hash not in ("{}", expected_ctx):
                        raise ApprovalTargetConflictError(
                            "Approved wp_draft_gate context no longer matches current project"
                        )
                    break
                proj = await deps.project_repo.get_project(
                    db, tenant_id=state["tenant_id"], project_id=state["project_id"]
                )
                art = await deps.article_repo.get_article(
                    db,
                    tenant_id=state["tenant_id"],
                    project_id=proj.id,
                    article_id=proj.approved_article_id or "",
                )
                seo = await deps.seo_repo.get_enrichment(
                    db,
                    tenant_id=state["tenant_id"],
                    project_id=proj.id,
                    article_id=art.id,
                    seo_id=proj.approved_seo_enrichment_id or "",
                )
                ctx_hash = json.dumps(
                    {
                        "article_id": art.id,
                        "article_version": art.version,
                        "seo_enrichment_id": seo.id,
                        "seo_version": seo.version,
                    },
                    sort_keys=True,
                )
            await _ensure_approval_or_interrupt(
                deps,
                state,
                step_key="wp_draft_gate",
                target_type="wp_draft_gate",
                target_id=state["project_id"],
                context_hash=ctx_hash,
            )

        await _record_step_completed(deps, state, "wp_draft_gate")
        return {"current_step_key": "wp_draft_gate"}

    async def wp_draft_create_node(state: ContentWorkflowState) -> ContentWorkflowState:
        await _record_step_running(deps, state, "wp_draft_create")
        async with open_tenant_session(
            state["tenant_id"], session_factory=deps.session_factory
        ) as db:
            # Verify run fencing before initiating external draft enqueue
            run = await deps.wf_repo.get_run(
                db, tenant_id=state["tenant_id"], run_id=state["run_id"]
            )
            if run.worker_id != state["worker_id"] or run.fencing_token != state["fencing_token"]:
                raise StaleFencingTokenError("Lost fencing token before wp_draft_create")

            job = await deps.wp_publish_svc.enqueue_create_draft(
                db,
                tenant_id=state["tenant_id"],
                project_id=state["project_id"],
                actor="workflow-coordinator",
                confirm_draft_only=True,
            )
            job_id = job.id
            job_status = job.status
            job_error = job.error_message

        if job_status in ("queued", "running", "retry_scheduled"):
            raise WaitingExternalError(
                "wp_draft_create",
                f"Waiting for WordPressSyncJob '{job_id}' to finish",
                external_job_id=job_id,
            )

        if job_status != "completed":
            raise ExternalDependencyFailedError(
                "wp_draft_create",
                error_code=f"wp_sync_{job_status}",
                message=job_error or f"WordPressSyncJob '{job_id}' ended in status '{job_status}'",
                external_job_id=job_id,
            )

        await _record_step_completed(deps, state, "wp_draft_create", {"wp_sync_job_id": job_id})
        return {"current_step_key": "wp_draft_create", "wp_sync_job_id": job_id}

    builder: StateGraph[ContentWorkflowState] = StateGraph(ContentWorkflowState)
    builder.add_node("keyword", keyword_node)
    builder.add_node("brief", brief_node)
    builder.add_node("article", article_node)
    builder.add_node("seo", seo_node)
    builder.add_node("media_readiness", media_readiness_node)
    builder.add_node("wp_draft_gate", wp_draft_gate_node)
    builder.add_node("wp_draft_create", wp_draft_create_node)

    builder.add_edge(START, "keyword")
    builder.add_edge("keyword", "brief")
    builder.add_edge("brief", "article")
    builder.add_edge("article", "seo")
    builder.add_edge("seo", "media_readiness")
    builder.add_edge("media_readiness", "wp_draft_gate")
    builder.add_edge("wp_draft_gate", "wp_draft_create")
    builder.add_edge("wp_draft_create", END)

    return builder.compile(checkpointer=checkpointer)
