"""Application service for CP-07 human approval synchronization and wp_draft_gate."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.base import utcnow
from icpe.db.models import ArticleSeoEnrichment, Recommendation
from icpe.db.workflow_models import (
    WorkflowApprovalRequest,
    WorkflowRun,
    WorkflowStepRun,
)
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.seo import SeoEnrichmentRepository
from icpe.repositories.workflows import WorkflowRepository
from icpe.schemas.seo import LinkDecisionItem
from icpe.security.auth import ADMIN_ROLES, EDITOR_ROLES
from icpe.services.approval_service import ApprovalService
from icpe.services.article_service import ArticleService
from icpe.services.content_project_service import ContentProjectService
from icpe.services.seo_service import SeoEnrichmentService
from icpe.services.wp_preflight_service import WpPreflightService

_ACTIVE_STEP_STATUSES: tuple[str, ...] = (
    "pending",
    "running",
    "waiting_approval",
    "waiting_external",
    "retry_scheduled",
)


@dataclass(frozen=True, slots=True)
class ApprovalDecisionResult:
    """Structured result for approval decisions without internal commits."""

    outcome: Literal["decided", "expired"]
    approval: WorkflowApprovalRequest
    run: WorkflowRun
    should_wakeup: bool = False
    error_code: str | None = None
    output_ref_json: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class PreparedDomainDecisionSync:
    """Phase 1 lock + correlation handle for domain `/decide` endpoints."""

    mode: Literal["standalone", "correlated", "expired"]
    approval: WorkflowApprovalRequest | None = None
    run: WorkflowRun | None = None
    pending_approvals: tuple[WorkflowApprovalRequest, ...] = ()
    active_steps: tuple[WorkflowStepRun, ...] = ()
    error_code: str | None = None


def _is_lock_or_deadlock_error(exc: DBAPIError) -> str | None:
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate == "55P03":
        return "lock_timeout"
    if sqlstate == "40P01":
        return "deadlock_detected"
    return None


def _check_required_role(required_role: str, actor_role: str) -> None:
    if required_role == "editor":
        allowed: tuple[str, ...] = EDITOR_ROLES
    elif required_role == "admin":
        allowed = ADMIN_ROLES
    elif required_role == "owner":
        allowed = ("owner",)
    else:
        allowed = ()

    if actor_role not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Role '{actor_role}' is not permitted to decide '{required_role}' approval",
        )


class WorkflowApprovalService:
    """Coordinates atomic approval decisions across domain entities and workflow state.

    Enforces canonical lock order:
    ContentProject → Target Domain Entity → WorkflowRun → WorkflowApprovalRequest (id ASC)
    → WorkflowStepRun (id ASC) → WorkflowDispatch.

    Never calls `session.commit()`; callers commit once and publish Redis wakeups post-commit.
    """

    def __init__(
        self,
        *,
        workflow_repo: WorkflowRepository | None = None,
        project_repo: ContentProjectRepository | None = None,
        article_repo: ArticleRepository | None = None,
        seo_repo: SeoEnrichmentRepository | None = None,
        project_svc: ContentProjectService | None = None,
        article_svc: ArticleService | None = None,
        seo_svc: SeoEnrichmentService | None = None,
        approval_svc: ApprovalService | None = None,
        preflight_svc: WpPreflightService | None = None,
        lock_timeout_ms: int = 5000,
    ) -> None:
        self._wf = workflow_repo or WorkflowRepository()
        self._projects = project_repo or ContentProjectRepository()
        self._articles = article_repo or ArticleRepository()
        self._seo = seo_repo or SeoEnrichmentRepository()
        self._project_svc = project_svc
        self._article_svc = article_svc
        self._seo_svc = seo_svc
        self._approval_svc = approval_svc or ApprovalService()
        self._preflight_svc = preflight_svc
        self._lock_timeout_ms = lock_timeout_ms

    def _get_project_svc(self) -> ContentProjectService:
        if self._project_svc is None:
            raise ValidationConflictError("ContentProjectService is not configured")
        return self._project_svc

    def _get_article_svc(self) -> ArticleService:
        if self._article_svc is None:
            raise ValidationConflictError("ArticleService is not configured")
        return self._article_svc

    def _get_seo_svc(self) -> SeoEnrichmentService:
        if self._seo_svc is None:
            raise ValidationConflictError("SeoEnrichmentService is not configured")
        return self._seo_svc

    def _get_preflight_svc(self) -> WpPreflightService:
        if self._preflight_svc is None:
            raise ValidationConflictError("WpPreflightService is not configured")
        return self._preflight_svc

    async def _lock_recommendation_for_update(
        self, db: AsyncSession, *, tenant_id: str, recommendation_id: str
    ) -> Recommendation:
        res = await db.execute(
            select(Recommendation)
            .where(
                Recommendation.id == recommendation_id,
                Recommendation.tenant_id == tenant_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        rec = res.scalar_one_or_none()
        if rec is None:
            raise EntityNotFoundError(
                f"Recommendation '{recommendation_id}' not found in tenant scope"
            )
        return rec

    async def _lookup_seo_article_id_nonlocking(
        self, db: AsyncSession, *, tenant_id: str, project_id: str, seo_id: str
    ) -> str:
        res = await db.execute(
            select(ArticleSeoEnrichment.article_id).where(
                ArticleSeoEnrichment.id == seo_id,
                ArticleSeoEnrichment.project_id == project_id,
                ArticleSeoEnrichment.tenant_id == tenant_id,
            )
        )
        article_id = res.scalar_one_or_none()
        if article_id is None:
            raise EntityNotFoundError(
                f"ArticleSeoEnrichment '{seo_id}' not found in project '{project_id}'"
            )
        return article_id

    async def _lock_domain_hierarchy_for_target(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        target_type: str,
        target_id: str,
        project_id: str | None = None,
        article_id: str | None = None,
    ) -> tuple[str | None, str | None, str | None]:
        """Acquire domain locks in canonical order: ContentProject → Target Domain Entity.

        Returns `(project_id, site_id, article_id)`.
        """
        if target_type == "recommendation":
            rec = await self._lock_recommendation_for_update(
                db, tenant_id=tenant_id, recommendation_id=target_id
            )
            return None, rec.site_id, None

        if project_id is None:
            raise ValidationConflictError(
                f"project_id is required to lock target_type '{target_type}'"
            )

        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project_id
        )

        if target_type == "wp_draft_gate":
            return project.id, project.site_id, project.approved_article_id

        if target_type == "brief":
            await self._projects.get_brief_for_update(
                db, tenant_id=tenant_id, project_id=project.id, brief_id=target_id
            )
            return project.id, project.site_id, None

        if target_type == "article":
            art = await self._articles.get_article_for_update(
                db, tenant_id=tenant_id, project_id=project.id, article_id=target_id
            )
            return project.id, project.site_id, art.id

        if target_type in ("seo_links", "seo_enrichment"):
            resolved_article_id = article_id or await self._lookup_seo_article_id_nonlocking(
                db, tenant_id=tenant_id, project_id=project.id, seo_id=target_id
            )
            await self._articles.get_article_for_update(
                db, tenant_id=tenant_id, project_id=project.id, article_id=resolved_article_id
            )
            await self._seo.get_enrichment_for_update(
                db,
                tenant_id=tenant_id,
                project_id=project.id,
                article_id=resolved_article_id,
                seo_id=target_id,
            )
            return project.id, project.site_id, resolved_article_id

        raise ValidationConflictError(f"Unsupported approval target_type '{target_type}'")

    async def _expire_run_approvals(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        run: WorkflowRun,
        pending_approvals: list[WorkflowApprovalRequest],
        active_steps: list[WorkflowStepRun],
        expired_approval: WorkflowApprovalRequest,
        now: datetime,
    ) -> None:
        """Expire target approval, cancel siblings, and move run to requires_attention."""
        for approval in pending_approvals:
            if approval.id == expired_approval.id or approval.expires_at <= now:
                approval.status = "expired"
                approval.version += 1
            else:
                approval.status = "cancelled"
                approval.version += 1
                approval.decision_reason = "sibling_approval_expired"

        expired_step_keys = {a.step_key for a in pending_approvals if a.status == "expired"}
        for step in active_steps:
            if step.step_key in expired_step_keys:
                step.status = "requires_attention"
                step.error_code = "approval_expired"
                step.finished_at = now
            else:
                step.status = "cancelled"
                step.finished_at = now

        dispatch = await self._wf.get_dispatch_for_update(db, tenant_id=tenant_id, run_id=run.id)
        if dispatch is not None:
            dispatch.status = "cancelled"
            dispatch.lease_expires_at = None

        run.status = "requires_attention"
        run.error_code = "approval_expired"
        run.version += 1

        await self._wf.append_event(
            db,
            tenant_id=tenant_id,
            run_id=run.id,
            step_key=expired_approval.step_key,
            event_type="approval.expired",
            actor_type="system",
            actor_id=None,
            details_json={
                "approval_id": expired_approval.id,
                "target_type": expired_approval.target_type,
                "target_id": expired_approval.target_id,
            },
        )
        await db.flush()

    async def _apply_multi_approval_transition(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        run: WorkflowRun,
        target_approval: WorkflowApprovalRequest,
        pending_approvals: list[WorkflowApprovalRequest],
        active_steps: list[WorkflowStepRun],
        decision: Literal["approved", "rejected"],
        reason: str | None,
        actor: str,
        now: datetime,
        output_ref_json: dict[str, Any] | None = None,
    ) -> ApprovalDecisionResult:
        remaining_pending = [a for a in pending_approvals if a.id != target_approval.id]
        target_step = next(
            (s for s in active_steps if s.step_key == target_approval.step_key), None
        )

        target_approval.status = decision
        target_approval.version += 1
        target_approval.decided_by = actor
        target_approval.decided_at = now
        target_approval.decision_reason = reason.strip() if reason and reason.strip() else None

        should_wakeup = False
        if decision == "approved":
            if target_step is not None:
                target_step.status = "completed"
                target_step.finished_at = now
                if output_ref_json:
                    target_step.output_ref_json = output_ref_json

            if remaining_pending:
                # Sibling pending approvals remain: keep waiting_approval, no dispatch/wakeup
                run.status = "waiting_approval"
                run.version += 1
            else:
                run.status = "queued"
                run.version += 1
                await self._wf.upsert_dispatch_queued(
                    db, tenant_id=tenant_id, run_id=run.id, available_at=now
                )
                should_wakeup = True

            event_type = "approval.approved"
        else:
            if target_step is not None:
                target_step.status = "failed"
                target_step.error_code = "approval_rejected"
                target_step.finished_at = now

            for sibling in remaining_pending:
                sibling.status = "cancelled"
                sibling.version += 1
                sibling.decided_by = actor
                sibling.decided_at = now
                sibling.decision_reason = "sibling_approval_rejected"

            for step in active_steps:
                if step.step_key != target_approval.step_key:
                    step.status = "cancelled"
                    step.finished_at = now

            dispatch = await self._wf.get_dispatch_for_update(
                db, tenant_id=tenant_id, run_id=run.id
            )
            if dispatch is not None:
                dispatch.status = "cancelled"
                dispatch.lease_expires_at = None

            run.status = "failed"
            run.error_code = "approval_rejected"
            run.finished_at = now
            run.version += 1
            event_type = "approval.rejected"

        await self._wf.append_event(
            db,
            tenant_id=tenant_id,
            run_id=run.id,
            step_key=target_approval.step_key,
            event_type=event_type,
            actor_type="user",
            actor_id=actor,
            details_json={
                "approval_id": target_approval.id,
                "target_type": target_approval.target_type,
                "target_id": target_approval.target_id,
                "remaining_pending_count": len(remaining_pending) if decision == "approved" else 0,
                "reason": reason,
                **({"output_ref": output_ref_json} if output_ref_json else {}),
            },
        )
        await db.flush()
        return ApprovalDecisionResult(
            outcome="decided",
            approval=target_approval,
            run=run,
            should_wakeup=should_wakeup,
            output_ref_json=output_ref_json,
        )

    async def create_approval(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        step_key: str,
        target_type: str,
        target_id: str,
        required_role: str,
        approval_context_hash: str,
        project_id: str | None = None,
        article_id: str | None = None,
        fencing_token: int | None = None,
        ttl_hours: int = 72,
    ) -> WorkflowApprovalRequest:
        """Create a pending approval in canonical lock order (`Domain → Run → Approval`)."""
        try:
            await self._wf.set_lock_timeout(db, timeout_ms=self._lock_timeout_ms)
            resolved_project_id = project_id
            if target_type != "recommendation" and resolved_project_id is None:
                run_preview = await self._wf.get_run(db, tenant_id=tenant_id, run_id=run_id)
                resolved_project_id = run_preview.project_id

            await self._lock_domain_hierarchy_for_target(
                db,
                tenant_id=tenant_id,
                target_type=target_type,
                target_id=target_id,
                project_id=resolved_project_id,
                article_id=article_id,
            )

            # Verify target has not already been decided standalone
            if target_type == "brief":
                brief = await self._projects.get_brief_for_update(
                    db,
                    tenant_id=tenant_id,
                    project_id=resolved_project_id or "",
                    brief_id=target_id,
                )
                if brief.status != "pending_approval":
                    raise ValidationConflictError(
                        f"Cannot create approval for brief '{target_id}' in status '{brief.status}'"
                    )
            elif target_type == "article":
                art = await self._articles.get_article_for_update(
                    db,
                    tenant_id=tenant_id,
                    project_id=resolved_project_id or "",
                    article_id=target_id,
                )
                if art.status != "pending_approval":
                    raise ValidationConflictError(
                        f"Cannot create approval for article '{target_id}' in status '{art.status}'"
                    )
            elif target_type == "seo_enrichment":
                seo = await self._seo.get_enrichment_for_update(
                    db,
                    tenant_id=tenant_id,
                    project_id=resolved_project_id or "",
                    article_id=article_id
                    or await self._lookup_seo_article_id_nonlocking(
                        db,
                        tenant_id=tenant_id,
                        project_id=resolved_project_id or "",
                        seo_id=target_id,
                    ),
                    seo_id=target_id,
                )
                if seo.status != "pending_approval":
                    raise ValidationConflictError(
                        f"Cannot create approval for seo_enrichment '{target_id}' "
                        f"in status '{seo.status}'"
                    )
            elif target_type == "recommendation":
                rec = await self._lock_recommendation_for_update(
                    db, tenant_id=tenant_id, recommendation_id=target_id
                )
                if rec.approval_status != "pending":
                    raise ValidationConflictError(
                        f"Cannot create approval for recommendation '{target_id}' "
                        f"in status '{rec.approval_status}'"
                    )
            elif target_type == "wp_draft_gate":
                proj = await self._projects.get_project_for_update(
                    db, tenant_id=tenant_id, project_id=target_id
                )
                if not proj.approved_article_id or not proj.approved_seo_enrichment_id:
                    raise ValidationConflictError(
                        "Cannot create wp_draft_gate approval without approved article "
                        "and SEO enrichment"
                    )

            run = await self._wf.get_run_for_update(db, tenant_id=tenant_id, run_id=run_id)
            assert run is not None
            if run.status not in ("running", "waiting_approval"):
                raise ValidationConflictError(
                    f"Cannot create approval for WorkflowRun '{run_id}' in status '{run.status}'"
                )
            if fencing_token is not None and run.fencing_token != fencing_token:
                raise ValidationConflictError(f"Stale fencing_token for WorkflowRun '{run_id}'")

            now = utcnow()
            ttl = max(1, min(720, ttl_hours))
            approval = await self._wf.create_approval_request(
                db,
                tenant_id=tenant_id,
                run_id=run.id,
                step_key=step_key,
                target_type=target_type,
                target_id=target_id,
                required_role=required_role,
                approval_context_hash=approval_context_hash,
                requested_at=now,
                expires_at=now + timedelta(hours=ttl),
            )

            steps = await self._wf.list_step_runs_for_update(
                db, tenant_id=tenant_id, run_id=run.id, statuses=("pending", "running")
            )
            step = next((s for s in steps if s.step_key == step_key), None)
            if step is not None:
                step.status = "waiting_approval"

            run.status = "waiting_approval"
            run.current_step_key = step_key
            run.version += 1
            await self._wf.append_event(
                db,
                tenant_id=tenant_id,
                run_id=run.id,
                step_key=step_key,
                event_type="approval.requested",
                actor_type="system",
                actor_id=None,
                details_json={
                    "approval_id": approval.id,
                    "target_type": target_type,
                    "target_id": target_id,
                },
            )
            await db.flush()
            return approval
        except DBAPIError as exc:
            kind = _is_lock_or_deadlock_error(exc)
            if kind is not None:
                await db.rollback()
                raise ValidationConflictError(f"Workflow lock conflict ({kind})") from exc
            raise

    async def decide_approval(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        approval_id: str,
        decision: Literal["approved", "rejected"],
        expected_version: int,
        reason: str | None,
        actor: str,
        actor_role: str,
        link_decisions: list[LinkDecisionItem] | None = None,
    ) -> ApprovalDecisionResult:
        """Decide a workflow approval atomically in canonical lock order."""
        try:
            # 1. Non-locking lookup to identify target & run
            preview = await self._wf.get_approval_nonlocking(
                db, tenant_id=tenant_id, approval_id=approval_id
            )
            run_preview = await self._wf.get_run(db, tenant_id=tenant_id, run_id=preview.run_id)

            # 2. For wp_draft_gate, run preflight OUTSIDE row-locking transaction/locks
            if preview.target_type == "wp_draft_gate" and decision == "approved":
                report = await self._get_preflight_svc().run_preflight(
                    db, tenant_id=tenant_id, project_id=preview.target_id
                )
                if not report.ok:
                    raise ValidationConflictError(
                        "WordPress preflight failed; resolve blocking errors before approving gate"
                    )

            await self._wf.set_lock_timeout(db, timeout_ms=self._lock_timeout_ms)

            # 3. Acquire locks in canonical order: ContentProject → Target Domain Entity
            project_id, site_id, article_id = await self._lock_domain_hierarchy_for_target(
                db,
                tenant_id=tenant_id,
                target_type=preview.target_type,
                target_id=preview.target_id,
                project_id=run_preview.project_id
                if preview.target_type != "recommendation"
                else None,
            )

            # 4. Lock WorkflowRun → all pending WorkflowApprovalRequest (id ASC) → target approval
            run = await self._wf.get_run_for_update(db, tenant_id=tenant_id, run_id=preview.run_id)
            assert run is not None
            pending_approvals = await self._wf.list_pending_approvals_for_run_for_update(
                db, tenant_id=tenant_id, run_id=run.id
            )
            target_approval = await self._wf.get_approval_for_update(
                db, tenant_id=tenant_id, approval_id=approval_id
            )
            active_steps = await self._wf.list_step_runs_for_update(
                db, tenant_id=tenant_id, run_id=run.id, statuses=_ACTIVE_STEP_STATUSES
            )

            # 5. Revalidate RBAC, status, version, and expiry under lock
            _check_required_role(target_approval.required_role, actor_role)
            if target_approval.status != "pending":
                raise ValidationConflictError(
                    f"WorkflowApprovalRequest '{approval_id}' is no longer pending "
                    f"(current: '{target_approval.status}')"
                )
            if target_approval.version != expected_version:
                raise ValidationConflictError(
                    f"WorkflowApprovalRequest version mismatch "
                    f"(expected {expected_version}, actual {target_approval.version})"
                )
            if run.status != "waiting_approval":
                raise ValidationConflictError(
                    f"WorkflowRun '{run.id}' is not waiting_approval (current: '{run.status}')"
                )

            now = utcnow()
            if target_approval.expires_at <= now:
                await self._expire_run_approvals(
                    db,
                    tenant_id=tenant_id,
                    run=run,
                    pending_approvals=pending_approvals,
                    active_steps=active_steps,
                    expired_approval=target_approval,
                    now=now,
                )
                return ApprovalDecisionResult(
                    outcome="expired",
                    approval=target_approval,
                    run=run,
                    should_wakeup=False,
                    error_code="approval_expired",
                )

            # 6. Execute domain decision in the same AsyncSession
            output_ref: dict[str, Any] | None = None
            if target_approval.target_type == "brief":
                assert project_id is not None
                await self._get_project_svc().decide_brief(
                    db,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    brief_id=target_approval.target_id,
                    decision=decision,
                    note=reason,
                    actor=actor,
                )
            elif target_approval.target_type == "article":
                assert project_id is not None
                await self._get_article_svc().decide_article(
                    db,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    article_id=target_approval.target_id,
                    decision=decision,
                    note=reason,
                    actor=actor,
                )
            elif target_approval.target_type == "seo_links":
                assert project_id is not None and article_id is not None
                if decision == "approved":
                    if not link_decisions:
                        raise HTTPException(
                            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="link_decisions is required when approving 'seo_links'",
                        )
                    new_enrichment = await self._get_seo_svc().decide_links(
                        db,
                        tenant_id=tenant_id,
                        project_id=project_id,
                        article_id=article_id,
                        seo_id=target_approval.target_id,
                        decisions=link_decisions,
                        actor=actor,
                    )
                    output_ref = {
                        "seo_enrichment_id": new_enrichment.id,
                        "seo_version": new_enrichment.version,
                    }
            elif target_approval.target_type == "seo_enrichment":
                assert project_id is not None and article_id is not None
                await self._get_seo_svc().decide_enrichment(
                    db,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    article_id=article_id,
                    seo_id=target_approval.target_id,
                    decision=decision,
                    note=reason,
                    actor=actor,
                )
            elif target_approval.target_type == "recommendation":
                assert site_id is not None
                await self._approval_svc.decide_recommendation(
                    db,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    recommendation_id=target_approval.target_id,
                    decision=decision,
                    note=reason,
                    actor=actor,
                )
            elif target_approval.target_type == "wp_draft_gate":
                assert project_id is not None
                if decision == "approved":
                    project = await self._projects.get_project_for_update(
                        db, tenant_id=tenant_id, project_id=project_id
                    )
                    if not project.approved_article_id or not project.approved_seo_enrichment_id:
                        raise ValidationConflictError(
                            "Project no longer has approved article and SEO enrichment"
                        )
                    art = await self._articles.get_article(
                        db,
                        tenant_id=tenant_id,
                        project_id=project.id,
                        article_id=project.approved_article_id,
                    )
                    seo = await self._seo.get_enrichment(
                        db,
                        tenant_id=tenant_id,
                        project_id=project.id,
                        article_id=art.id,
                        seo_id=project.approved_seo_enrichment_id,
                    )
                    if art.status != "approved" or not art.ready_for_handoff:
                        raise ValidationConflictError(
                            "Approved article is no longer ready for handoff"
                        )
                    if seo.status != "approved" or not seo.ready_for_handoff:
                        raise ValidationConflictError("Approved SEO enrichment is no longer ready")
                    try:
                        pinned = json.loads(target_approval.approval_context_hash)
                        if isinstance(pinned, dict):
                            if pinned.get("article_id") and pinned.get("article_id") != art.id:
                                raise ValidationConflictError(
                                    "Approved article changed since gate creation"
                                )
                            if (
                                pinned.get("article_version")
                                and pinned.get("article_version") != art.version
                            ):
                                raise ValidationConflictError(
                                    "Approved article version changed since gate creation"
                                )
                            if (
                                pinned.get("seo_enrichment_id")
                                and pinned.get("seo_enrichment_id") != seo.id
                            ):
                                raise ValidationConflictError(
                                    "Approved SEO enrichment changed since gate creation"
                                )
                            if (
                                pinned.get("seo_version")
                                and pinned.get("seo_version") != seo.version
                            ):
                                raise ValidationConflictError(
                                    "Approved SEO version changed since gate creation"
                                )
                    except json.JSONDecodeError:
                        pass
                    output_ref = {
                        "project_id": project.id,
                        "article_id": art.id,
                        "article_version": art.version,
                        "seo_enrichment_id": seo.id,
                        "seo_version": seo.version,
                    }

            # 7. Apply multi-approval transition rules
            return await self._apply_multi_approval_transition(
                db,
                tenant_id=tenant_id,
                run=run,
                target_approval=target_approval,
                pending_approvals=pending_approvals,
                active_steps=active_steps,
                decision=decision,
                reason=reason,
                actor=actor,
                now=now,
                output_ref_json=output_ref,
            )
        except DBAPIError as exc:
            kind = _is_lock_or_deadlock_error(exc)
            if kind is not None:
                await db.rollback()
                raise ValidationConflictError(f"Workflow lock conflict ({kind})") from exc
            raise

    async def prepare_domain_decision_sync(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        target_type: str,
        target_id: str,
        project_id: str | None = None,
        article_id: str | None = None,
        actor_role: str | None = None,
    ) -> PreparedDomainDecisionSync:
        """Phase 1 of domain `/decide` sync: lock domain and correlate workflow approval."""
        try:
            await self._wf.set_lock_timeout(db, timeout_ms=self._lock_timeout_ms)
            await self._lock_domain_hierarchy_for_target(
                db,
                tenant_id=tenant_id,
                target_type=target_type,
                target_id=target_id,
                project_id=project_id,
                article_id=article_id,
            )

            pending_matches = await self._wf.list_pending_approvals_for_target(
                db, tenant_id=tenant_id, target_type=target_type, target_id=target_id
            )
            if len(pending_matches) > 1:
                raise ValidationConflictError("ambiguous_workflow_approval_correlation")

            if len(pending_matches) == 0:
                latest = await self._wf.get_latest_approval_for_target(
                    db, tenant_id=tenant_id, target_type=target_type, target_id=target_id
                )
                if latest is not None and latest.status in ("cancelled", "expired"):
                    raise ValidationConflictError(
                        f"Cannot decide '{target_type}' '{target_id}' standalone: "
                        f"correlated workflow approval is '{latest.status}'"
                    )
                return PreparedDomainDecisionSync(mode="standalone")

            match = pending_matches[0]
            run = await self._wf.get_run_for_update(db, tenant_id=tenant_id, run_id=match.run_id)
            assert run is not None
            pending_approvals = await self._wf.list_pending_approvals_for_run_for_update(
                db, tenant_id=tenant_id, run_id=run.id
            )
            target_approval = await self._wf.get_approval_for_update(
                db, tenant_id=tenant_id, approval_id=match.id
            )
            active_steps = await self._wf.list_step_runs_for_update(
                db, tenant_id=tenant_id, run_id=run.id, statuses=_ACTIVE_STEP_STATUSES
            )

            if actor_role is not None:
                _check_required_role(target_approval.required_role, actor_role)
            if target_approval.status != "pending":
                raise ValidationConflictError(
                    f"Correlated workflow approval '{target_approval.id}' "
                    f"is '{target_approval.status}'"
                )
            if run.status != "waiting_approval":
                raise ValidationConflictError(
                    f"Correlated WorkflowRun '{run.id}' is '{run.status}', "
                    "expected 'waiting_approval'"
                )

            now = utcnow()
            if target_approval.expires_at <= now:
                await self._expire_run_approvals(
                    db,
                    tenant_id=tenant_id,
                    run=run,
                    pending_approvals=pending_approvals,
                    active_steps=active_steps,
                    expired_approval=target_approval,
                    now=now,
                )
                return PreparedDomainDecisionSync(
                    mode="expired",
                    approval=target_approval,
                    run=run,
                    error_code="approval_expired",
                )

            return PreparedDomainDecisionSync(
                mode="correlated",
                approval=target_approval,
                run=run,
                pending_approvals=tuple(pending_approvals),
                active_steps=tuple(active_steps),
            )
        except DBAPIError as exc:
            kind = _is_lock_or_deadlock_error(exc)
            if kind is not None:
                await db.rollback()
                raise ValidationConflictError(f"Workflow lock conflict ({kind})") from exc
            raise

    async def apply_domain_decision_sync(
        self,
        db: AsyncSession,
        prepared: PreparedDomainDecisionSync,
        *,
        tenant_id: str,
        decision: Literal["approved", "rejected"],
        reason: str | None,
        actor: str,
        output_ref_json: dict[str, Any] | None = None,
    ) -> ApprovalDecisionResult | None:
        """Phase 2 of domain `/decide` sync: apply workflow transitions in same session."""
        if prepared.mode != "correlated":
            return None
        assert prepared.approval is not None and prepared.run is not None
        return await self._apply_multi_approval_transition(
            db,
            tenant_id=tenant_id,
            run=prepared.run,
            target_approval=prepared.approval,
            pending_approvals=list(prepared.pending_approvals),
            active_steps=list(prepared.active_steps),
            decision=decision,
            reason=reason,
            actor=actor,
            now=utcnow(),
            output_ref_json=output_ref_json,
        )
