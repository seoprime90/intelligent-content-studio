"""Application service for CP-07 workflow run lifecycle, cancellation, and recovery."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.config import get_settings
from icpe.db.base import utcnow
from icpe.db.workflow_models import WorkflowApprovalRequest, WorkflowRun
from icpe.repositories.base import ValidationConflictError
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.workflows import WorkflowRepository

_CANCELLABLE_RUN_STATUSES: frozenset[str] = frozenset(
    {
        "queued",
        "running",
        "waiting_approval",
        "waiting_external",
        "retry_scheduled",
        "paused",
    }
)

_PAUSABLE_RUN_STATUSES: frozenset[str] = frozenset(
    {
        "queued",
        "running",
        "waiting_approval",
        "waiting_external",
        "retry_scheduled",
    }
)

_ACTIVE_STEP_STATUSES: tuple[str, ...] = (
    "pending",
    "running",
    "waiting_approval",
    "waiting_external",
    "retry_scheduled",
)


@dataclass(frozen=True, slots=True)
class WorkflowRunMutationResult:
    """Structured result for workflow run mutations without internal commits."""

    run: WorkflowRun
    should_wakeup: bool = False
    created: bool = False


def _is_lock_or_deadlock_error(exc: DBAPIError) -> str | None:
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate == "55P03":
        return "lock_timeout"
    if sqlstate == "40P01":
        return "deadlock_detected"
    return None


class WorkflowService:
    """Manages workflow run creation, pause/resume, cancellation, expiry, and recovery.

    Never calls `session.commit()`; callers commit once and publish Redis wakeups post-commit.
    """

    def __init__(
        self,
        *,
        workflow_repo: WorkflowRepository | None = None,
        project_repo: ContentProjectRepository | None = None,
        lock_timeout_ms: int = 5000,
    ) -> None:
        self._wf = workflow_repo or WorkflowRepository()
        self._projects = project_repo or ContentProjectRepository()
        self._lock_timeout_ms = lock_timeout_ms

    async def create_run(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        definition_id: str,
        version: int,
        project_id: str,
        site_id: str,
        idempotency_key: str,
        actor: str,
    ) -> WorkflowRunMutationResult:
        existing = await self._wf.get_run_by_idempotency_key(
            db, tenant_id=tenant_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            return WorkflowRunMutationResult(run=existing, should_wakeup=False, created=False)

        definition, def_version = await self._wf.get_definition_version(
            db, tenant_id=tenant_id, definition_id=definition_id, version=version
        )
        if not definition.enabled:
            raise ValidationConflictError(
                f"WorkflowDefinition '{definition_id}' is disabled for this tenant"
            )

        project = await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        if project.site_id != site_id:
            raise ValidationConflictError(
                f"ContentProject '{project_id}' does not belong to site '{site_id}'"
            )

        run = await self._wf.create_run(
            db,
            tenant_id=tenant_id,
            definition_version_id=def_version.id,
            project_id=project_id,
            site_id=site_id,
            idempotency_key=idempotency_key,
            status="queued",
        )
        await self._wf.upsert_dispatch_queued(db, tenant_id=tenant_id, run_id=run.id)
        await self._wf.append_event(
            db,
            tenant_id=tenant_id,
            run_id=run.id,
            step_key=None,
            event_type="workflow.run.created",
            actor_type="user",
            actor_id=actor,
            details_json={"definition_id": definition_id, "version": version},
        )
        return WorkflowRunMutationResult(run=run, should_wakeup=True, created=True)

    async def pause_run(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        expected_version: int,
        reason: str | None,
        actor: str,
    ) -> WorkflowRunMutationResult:
        try:
            await self._wf.set_lock_timeout(db, timeout_ms=self._lock_timeout_ms)
            run = await self._wf.get_run_for_update(db, tenant_id=tenant_id, run_id=run_id)
            assert run is not None
            if run.version != expected_version:
                raise ValidationConflictError(
                    f"WorkflowRun version mismatch (expected {expected_version}, "
                    f"actual {run.version})"
                )
            if run.status not in _PAUSABLE_RUN_STATUSES:
                raise ValidationConflictError(
                    f"WorkflowRun '{run_id}' cannot be paused from status '{run.status}'"
                )

            run.status = "paused"
            run.version += 1
            dispatch = await self._wf.get_dispatch_for_update(
                db, tenant_id=tenant_id, run_id=run.id
            )
            if dispatch is not None and dispatch.status == "queued":
                dispatch.status = "paused"
            await self._wf.append_event(
                db,
                tenant_id=tenant_id,
                run_id=run.id,
                step_key=run.current_step_key,
                event_type="workflow.run.paused",
                actor_type="user",
                actor_id=actor,
                details_json={"reason": reason} if reason else {},
            )
            await db.flush()
            return WorkflowRunMutationResult(run=run, should_wakeup=False)
        except DBAPIError as exc:
            kind = _is_lock_or_deadlock_error(exc)
            if kind is not None:
                await db.rollback()
                raise ValidationConflictError(f"Workflow lock conflict ({kind})") from exc
            raise

    async def resume_run(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        expected_version: int,
        reason: str | None,
        actor: str,
    ) -> WorkflowRunMutationResult:
        try:
            await self._wf.set_lock_timeout(db, timeout_ms=self._lock_timeout_ms)
            run = await self._wf.get_run_for_update(db, tenant_id=tenant_id, run_id=run_id)
            assert run is not None
            if run.version != expected_version:
                raise ValidationConflictError(
                    f"WorkflowRun version mismatch (expected {expected_version}, "
                    f"actual {run.version})"
                )
            if run.status != "paused":
                raise ValidationConflictError(
                    f"WorkflowRun '{run_id}' must be 'paused' to resume (current: '{run.status}')"
                )

            pending_approvals = await self._wf.list_pending_approvals_for_run_for_update(
                db, tenant_id=tenant_id, run_id=run.id
            )
            if pending_approvals:
                run.status = "waiting_approval"
                should_wakeup = False
            else:
                run.status = "queued"
                await self._wf.upsert_dispatch_queued(db, tenant_id=tenant_id, run_id=run.id)
                should_wakeup = True

            run.version += 1
            await self._wf.append_event(
                db,
                tenant_id=tenant_id,
                run_id=run.id,
                step_key=run.current_step_key,
                event_type="workflow.run.resumed",
                actor_type="user",
                actor_id=actor,
                details_json={"reason": reason} if reason else {},
            )
            await db.flush()
            return WorkflowRunMutationResult(run=run, should_wakeup=should_wakeup)
        except DBAPIError as exc:
            kind = _is_lock_or_deadlock_error(exc)
            if kind is not None:
                await db.rollback()
                raise ValidationConflictError(f"Workflow lock conflict ({kind})") from exc
            raise

    async def cancel_run(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        expected_version: int,
        reason: str | None,
        actor: str,
    ) -> WorkflowRunMutationResult:
        """Cancel a non-terminal run and all its pending approvals and active steps atomically."""
        try:
            await self._wf.set_lock_timeout(db, timeout_ms=self._lock_timeout_ms)
            run = await self._wf.get_run_for_update(db, tenant_id=tenant_id, run_id=run_id)
            assert run is not None
            if run.version != expected_version:
                raise ValidationConflictError(
                    f"WorkflowRun version mismatch (expected {expected_version}, "
                    f"actual {run.version})"
                )
            if run.status not in _CANCELLABLE_RUN_STATUSES:
                raise ValidationConflictError(
                    f"WorkflowRun '{run_id}' cannot be cancelled from status '{run.status}'"
                )

            now = utcnow()
            pending_approvals = await self._wf.list_pending_approvals_for_run_for_update(
                db, tenant_id=tenant_id, run_id=run.id
            )
            for approval in pending_approvals:
                approval.status = "cancelled"
                approval.version += 1
                approval.decided_by = actor
                approval.decided_at = now
                approval.decision_reason = reason or "run_cancelled"

            active_steps = await self._wf.list_step_runs_for_update(
                db, tenant_id=tenant_id, run_id=run.id, statuses=_ACTIVE_STEP_STATUSES
            )
            for step in active_steps:
                step.status = "cancelled"
                step.finished_at = now

            dispatch = await self._wf.get_dispatch_for_update(
                db, tenant_id=tenant_id, run_id=run.id
            )
            if dispatch is not None:
                dispatch.status = "cancelled"
                dispatch.lease_expires_at = None

            run.status = "cancelled"
            run.version += 1
            run.finished_at = now
            await self._wf.append_event(
                db,
                tenant_id=tenant_id,
                run_id=run.id,
                step_key=run.current_step_key,
                event_type="workflow.run.cancelled",
                actor_type="user",
                actor_id=actor,
                details_json={
                    "cancelled_approval_ids": [a.id for a in pending_approvals],
                    "reason": reason,
                },
            )
            await db.flush()
            return WorkflowRunMutationResult(run=run, should_wakeup=False)
        except DBAPIError as exc:
            kind = _is_lock_or_deadlock_error(exc)
            if kind is not None:
                await db.rollback()
                raise ValidationConflictError(f"Workflow lock conflict ({kind})") from exc
            raise

    async def recover_run(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        action: str,
        expected_version: int,
        reason: str | None,
        actor: str,
        approval_ttl_hours: int = 72,
    ) -> WorkflowRunMutationResult:
        """Recover a `requires_attention` run via `cancel` or `reopen_approval`."""
        try:
            await self._wf.set_lock_timeout(db, timeout_ms=self._lock_timeout_ms)
            run = await self._wf.get_run_for_update(db, tenant_id=tenant_id, run_id=run_id)
            assert run is not None
            if run.version != expected_version:
                raise ValidationConflictError(
                    f"WorkflowRun version mismatch (expected {expected_version}, "
                    f"actual {run.version})"
                )
            if run.status != "requires_attention":
                raise ValidationConflictError(
                    f"WorkflowRun '{run_id}' must be in 'requires_attention' to recover "
                    f"(current: '{run.status}')"
                )

            now = utcnow()
            if action == "cancel":
                pending_approvals = await self._wf.list_pending_approvals_for_run_for_update(
                    db, tenant_id=tenant_id, run_id=run.id
                )
                for approval in pending_approvals:
                    approval.status = "cancelled"
                    approval.version += 1
                    approval.decided_by = actor
                    approval.decided_at = now
                    approval.decision_reason = reason or "recovery_cancelled"

                steps = await self._wf.list_step_runs_for_update(
                    db,
                    tenant_id=tenant_id,
                    run_id=run.id,
                    statuses=(*_ACTIVE_STEP_STATUSES, "requires_attention"),
                )
                for step in steps:
                    step.status = "cancelled"
                    step.finished_at = now

                dispatch = await self._wf.get_dispatch_for_update(
                    db, tenant_id=tenant_id, run_id=run.id
                )
                if dispatch is not None:
                    dispatch.status = "cancelled"
                    dispatch.lease_expires_at = None

                run.status = "cancelled"
                run.version += 1
                run.finished_at = now
                await self._wf.append_event(
                    db,
                    tenant_id=tenant_id,
                    run_id=run.id,
                    step_key=run.current_step_key,
                    event_type="workflow.run.recovered_cancelled",
                    actor_type="user",
                    actor_id=actor,
                    details_json={"reason": reason} if reason else {},
                )
                await db.flush()
                return WorkflowRunMutationResult(run=run, should_wakeup=False)

            if action != "reopen_approval":
                raise ValidationConflictError(f"Unsupported recovery action '{action}'")

            # Locate steps in requires_attention or cancelled-by-expiry
            from sqlalchemy import select

            res = await db.execute(
                select(WorkflowApprovalRequest)
                .where(
                    WorkflowApprovalRequest.tenant_id == tenant_id,
                    WorkflowApprovalRequest.run_id == run.id,
                    WorkflowApprovalRequest.status.in_(("expired", "cancelled")),
                )
                .order_by(
                    WorkflowApprovalRequest.requested_at.desc(), WorkflowApprovalRequest.id.asc()
                )
            )
            historical = list(res.scalars().all())
            # Re-open one fresh approval per distinct step_key that was expired or sibling-cancelled
            to_reopen: dict[str, WorkflowApprovalRequest] = {}
            for row in historical:
                is_expired_or_sibling = (
                    row.status == "expired" or row.decision_reason == "sibling_approval_expired"
                )
                if is_expired_or_sibling and row.step_key not in to_reopen:
                    to_reopen[row.step_key] = row

            if not to_reopen:
                raise ValidationConflictError(
                    f"WorkflowRun '{run_id}' has no expired approval eligible for reopen_approval"
                )

            steps = await self._wf.list_step_runs_for_update(
                db,
                tenant_id=tenant_id,
                run_id=run.id,
                statuses=("requires_attention", "cancelled"),
            )
            step_by_key = {s.step_key: s for s in steps}

            ttl = max(1, min(720, approval_ttl_hours))
            expires_at = now + timedelta(hours=ttl)
            reopened_ids: list[str] = []
            for step_key in sorted(to_reopen.keys()):
                prev = to_reopen[step_key]
                fresh = await self._wf.create_approval_request(
                    db,
                    tenant_id=tenant_id,
                    run_id=run.id,
                    step_key=prev.step_key,
                    target_type=prev.target_type,
                    target_id=prev.target_id,
                    required_role=prev.required_role,
                    approval_context_hash=prev.approval_context_hash,
                    requested_at=now,
                    expires_at=expires_at,
                )
                reopened_ids.append(fresh.id)
                if step_key in step_by_key:
                    step_by_key[step_key].status = "waiting_approval"
                    step_by_key[step_key].error_code = None
                    step_by_key[step_key].finished_at = None

            run.status = "waiting_approval"
            run.error_code = None
            run.error_message = None
            run.version += 1
            await self._wf.append_event(
                db,
                tenant_id=tenant_id,
                run_id=run.id,
                step_key=run.current_step_key,
                event_type="workflow.approval.reopened",
                actor_type="user",
                actor_id=actor,
                details_json={"reopened_approval_ids": reopened_ids, "reason": reason},
            )
            await db.flush()
            return WorkflowRunMutationResult(run=run, should_wakeup=False)
        except DBAPIError as exc:
            kind = _is_lock_or_deadlock_error(exc)
            if kind is not None:
                await db.rollback()
                raise ValidationConflictError(f"Workflow lock conflict ({kind})") from exc
            raise

    async def reconcile_expired_approvals(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[str]:
        """Reconcile expired pending approvals atomically in canonical lock order.

        Returns the list of expired approval IDs processed in this pass.
        """
        current_time = now or utcnow()
        due = await self._wf.list_due_pending_approvals_nonlocking(
            db, tenant_id=tenant_id, now=current_time, limit=limit
        )
        if not due:
            return []

        seen_runs: set[str] = set()
        expired_ids: list[str] = []
        for candidate in due:
            if candidate.run_id in seen_runs:
                continue
            seen_runs.add(candidate.run_id)

            run = await self._wf.get_run_for_update(
                db, tenant_id=tenant_id, run_id=candidate.run_id, skip_locked=True
            )
            if run is None or run.status != "waiting_approval":
                continue

            pending = await self._wf.list_pending_approvals_for_run_for_update(
                db, tenant_id=tenant_id, run_id=run.id
            )
            due_in_run = [a for a in pending if a.expires_at <= current_time]
            if not due_in_run:
                continue

            due_step_keys = {a.step_key for a in due_in_run}
            due_ids = {a.id for a in due_in_run}

            for approval in pending:
                if approval.id in due_ids:
                    approval.status = "expired"
                    approval.version += 1
                    expired_ids.append(approval.id)
                else:
                    approval.status = "cancelled"
                    approval.version += 1
                    approval.decision_reason = "sibling_approval_expired"

            steps = await self._wf.list_step_runs_for_update(
                db, tenant_id=tenant_id, run_id=run.id, statuses=_ACTIVE_STEP_STATUSES
            )
            for step in steps:
                if step.step_key in due_step_keys:
                    step.status = "requires_attention"
                    step.error_code = "approval_expired"
                    step.finished_at = current_time
                else:
                    step.status = "cancelled"
                    step.finished_at = current_time

            dispatch = await self._wf.get_dispatch_for_update(
                db, tenant_id=tenant_id, run_id=run.id
            )
            if dispatch is not None:
                dispatch.status = "cancelled"
                dispatch.lease_expires_at = None

            run.status = "requires_attention"
            run.error_code = "approval_expired"
            run.version += 1

            for exp_approval in due_in_run:
                await self._wf.append_event(
                    db,
                    tenant_id=tenant_id,
                    run_id=run.id,
                    step_key=exp_approval.step_key,
                    event_type="approval.expired",
                    actor_type="system",
                    actor_id=None,
                    details_json={
                        "approval_id": exp_approval.id,
                        "target_type": exp_approval.target_type,
                        "target_id": exp_approval.target_id,
                    },
                )

        await db.flush()
        return expired_ids


def get_default_workflow_service() -> WorkflowService:
    settings = get_settings()
    del settings
    return WorkflowService()
