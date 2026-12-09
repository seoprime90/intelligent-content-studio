"""Versioned API v1 routes for CP-07 workflow runs and human approvals."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import (
    get_tenant_db,
    get_workflow_approval_service,
    get_workflow_repo,
    get_workflow_service,
    get_workflow_wakeup_bus,
)
from icpe.config import Settings, get_settings
from icpe.repositories.workflows import WorkflowRepository
from icpe.schemas.workflows import (
    WorkflowApprovalDecisionRequest,
    WorkflowApprovalRequestRead,
    WorkflowDefinitionRead,
    WorkflowEventRead,
    WorkflowRunControlRequest,
    WorkflowRunRead,
    WorkflowRunRecoverRequest,
    WorkflowRunStartRequest,
    WorkflowRunStatus,
    WorkflowStepRunRead,
)
from icpe.security.auth import (
    ADMIN_ROLES,
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    require_roles,
)
from icpe.services.workflow_approval_service import WorkflowApprovalService
from icpe.services.workflow_service import WorkflowService
from icpe.services.wp_wakeup import WordPressWakeupBus


def require_workflows_enabled(
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Fail closed with 404 when CP-07 workflows are disabled."""
    if not settings.cp07_workflows_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="CP-07 workflows are disabled.",
        )


workflows_router = APIRouter(
    prefix="/workflows",
    tags=["workflows"],
    dependencies=[Depends(require_workflows_enabled)],
)
workflow_runs_router = APIRouter(
    prefix="/workflow-runs",
    tags=["workflows"],
    dependencies=[Depends(require_workflows_enabled)],
)
workflow_approvals_router = APIRouter(
    prefix="/workflow-approvals",
    tags=["workflows"],
    dependencies=[Depends(require_workflows_enabled)],
)


@workflows_router.get("", response_model=list[WorkflowDefinitionRead])
async def list_workflow_definitions(
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_repo: Annotated[WorkflowRepository, Depends(get_workflow_repo)],
) -> list[WorkflowDefinitionRead]:
    items = await wf_repo.list_definitions(db, tenant_id=ctx.tenant_id, enabled_only=True)
    return [WorkflowDefinitionRead.model_validate(item) for item in items]


@workflows_router.get("/{definition_id}", response_model=WorkflowDefinitionRead)
async def get_workflow_definition(
    definition_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_repo: Annotated[WorkflowRepository, Depends(get_workflow_repo)],
) -> WorkflowDefinitionRead:
    definition = await wf_repo.get_definition(
        db, tenant_id=ctx.tenant_id, definition_id=definition_id
    )
    return WorkflowDefinitionRead.model_validate(definition)


@workflow_runs_router.post(
    "",
    response_model=WorkflowRunRead,
    status_code=status.HTTP_201_CREATED,
)
async def start_workflow_run(
    body: WorkflowRunStartRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_svc: Annotated[WorkflowService, Depends(get_workflow_service)],
    wakeup_bus: Annotated[WordPressWakeupBus, Depends(get_workflow_wakeup_bus)],
) -> WorkflowRunRead:
    res = await wf_svc.create_run(
        db,
        tenant_id=ctx.tenant_id,
        definition_id=body.definition_id,
        version=body.version,
        project_id=body.project_id,
        site_id=body.site_id,
        idempotency_key=body.idempotency_key,
        actor=ctx.actor,
    )
    await db.commit()
    if res.should_wakeup:
        await wakeup_bus.publish_wakeup(job_id=res.run.id, tenant_id=ctx.tenant_id)
    return WorkflowRunRead.model_validate(res.run)


@workflow_runs_router.get("", response_model=list[WorkflowRunRead])
async def list_workflow_runs(
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_repo: Annotated[WorkflowRepository, Depends(get_workflow_repo)],
    run_status: Annotated[WorkflowRunStatus | None, Query(alias="status")] = None,
    project_id: str | None = None,
    site_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[WorkflowRunRead]:
    runs = await wf_repo.list_runs(
        db,
        tenant_id=ctx.tenant_id,
        status=run_status,
        project_id=project_id,
        site_id=site_id,
        limit=limit,
        offset=offset,
    )
    return [WorkflowRunRead.model_validate(run) for run in runs]


@workflow_runs_router.get("/{run_id}", response_model=WorkflowRunRead)
async def get_workflow_run(
    run_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_repo: Annotated[WorkflowRepository, Depends(get_workflow_repo)],
) -> WorkflowRunRead:
    run = await wf_repo.get_run(db, tenant_id=ctx.tenant_id, run_id=run_id)
    steps = await wf_repo.list_step_runs_for_run(db, tenant_id=ctx.tenant_id, run_id=run.id)
    approvals = await wf_repo.list_approvals_for_run(db, tenant_id=ctx.tenant_id, run_id=run.id)
    base = WorkflowRunRead.model_validate(run)
    return base.model_copy(
        update={
            "steps": [WorkflowStepRunRead.model_validate(s) for s in steps],
            "approvals": [WorkflowApprovalRequestRead.model_validate(a) for a in approvals],
        }
    )


@workflow_runs_router.get("/{run_id}/events", response_model=list[WorkflowEventRead])
async def list_workflow_run_events(
    run_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_repo: Annotated[WorkflowRepository, Depends(get_workflow_repo)],
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[WorkflowEventRead]:
    await wf_repo.get_run(db, tenant_id=ctx.tenant_id, run_id=run_id)
    events = await wf_repo.list_events(
        db, tenant_id=ctx.tenant_id, run_id=run_id, limit=limit, offset=offset
    )
    return [WorkflowEventRead.model_validate(evt) for evt in events]


@workflow_runs_router.post("/{run_id}/pause", response_model=WorkflowRunRead)
async def pause_workflow_run(
    run_id: str,
    body: WorkflowRunControlRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_svc: Annotated[WorkflowService, Depends(get_workflow_service)],
) -> WorkflowRunRead:
    res = await wf_svc.pause_run(
        db,
        tenant_id=ctx.tenant_id,
        run_id=run_id,
        expected_version=body.expected_version,
        reason=body.reason,
        actor=ctx.actor,
    )
    await db.commit()
    return WorkflowRunRead.model_validate(res.run)


@workflow_runs_router.post("/{run_id}/resume", response_model=WorkflowRunRead)
async def resume_workflow_run(
    run_id: str,
    body: WorkflowRunControlRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_svc: Annotated[WorkflowService, Depends(get_workflow_service)],
    wakeup_bus: Annotated[WordPressWakeupBus, Depends(get_workflow_wakeup_bus)],
) -> WorkflowRunRead:
    res = await wf_svc.resume_run(
        db,
        tenant_id=ctx.tenant_id,
        run_id=run_id,
        expected_version=body.expected_version,
        reason=body.reason,
        actor=ctx.actor,
    )
    await db.commit()
    if res.should_wakeup:
        await wakeup_bus.publish_wakeup(job_id=res.run.id, tenant_id=ctx.tenant_id)
    return WorkflowRunRead.model_validate(res.run)


@workflow_runs_router.post("/{run_id}/cancel", response_model=WorkflowRunRead)
async def cancel_workflow_run(
    run_id: str,
    body: WorkflowRunControlRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_svc: Annotated[WorkflowService, Depends(get_workflow_service)],
) -> WorkflowRunRead:
    res = await wf_svc.cancel_run(
        db,
        tenant_id=ctx.tenant_id,
        run_id=run_id,
        expected_version=body.expected_version,
        reason=body.reason,
        actor=ctx.actor,
    )
    await db.commit()
    return WorkflowRunRead.model_validate(res.run)


@workflow_runs_router.post("/{run_id}/recover", response_model=WorkflowRunRead)
async def recover_workflow_run(
    run_id: str,
    body: WorkflowRunRecoverRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_svc: Annotated[WorkflowService, Depends(get_workflow_service)],
) -> WorkflowRunRead:
    res = await wf_svc.recover_run(
        db,
        tenant_id=ctx.tenant_id,
        run_id=run_id,
        action=body.action,
        expected_version=body.expected_version,
        reason=body.reason,
        actor=ctx.actor,
    )
    await db.commit()
    return WorkflowRunRead.model_validate(res.run)


@workflow_approvals_router.post(
    "/{approval_id}/decision",
    response_model=WorkflowApprovalRequestRead,
)
async def decide_workflow_approval(
    approval_id: str,
    body: WorkflowApprovalDecisionRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    wf_approval_svc: Annotated[WorkflowApprovalService, Depends(get_workflow_approval_service)],
    wakeup_bus: Annotated[WordPressWakeupBus, Depends(get_workflow_wakeup_bus)],
) -> WorkflowApprovalRequestRead:
    res = await wf_approval_svc.decide_approval(
        db,
        tenant_id=ctx.tenant_id,
        approval_id=approval_id,
        decision=body.decision,
        expected_version=body.expected_version,
        reason=body.reason,
        actor=ctx.actor,
        actor_role=ctx.role,
        link_decisions=body.link_decisions,
    )
    await db.commit()
    if res.outcome == "expired":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "approval_expired",
                "message": "Workflow approval request has expired.",
            },
        )
    if res.should_wakeup:
        await wakeup_bus.publish_wakeup(job_id=res.run.id, tenant_id=ctx.tenant_id)
    return WorkflowApprovalRequestRead.model_validate(res.approval)


async def execute_with_optional_workflow_sync[T](
    *,
    db: AsyncSession,
    settings: Settings,
    wf_approval_svc: WorkflowApprovalService,
    wakeup_bus: WordPressWakeupBus,
    tenant_id: str,
    target_type: str,
    target_id: str,
    actor: str,
    actor_role: str,
    decision: Literal["approved", "rejected"],
    reason: str | None,
    domain_call: Callable[[], Awaitable[T]],
    project_id: str | None = None,
    article_id: str | None = None,
    output_ref_fn: Callable[[T], dict[str, Any]] | None = None,
) -> T:
    """Execute a domain decision with optional two-phase workflow sync when enabled."""
    if not settings.cp07_workflows_enabled:
        result = await domain_call()
        await db.commit()
        return result

    prep = await wf_approval_svc.prepare_domain_decision_sync(
        db,
        tenant_id=tenant_id,
        target_type=target_type,
        target_id=target_id,
        project_id=project_id,
        article_id=article_id,
        actor_role=actor_role,
    )
    if prep.mode == "expired":
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "approval_expired",
                "message": "Correlated workflow approval has expired.",
            },
        )
    result = await domain_call()
    output_ref = output_ref_fn(result) if output_ref_fn is not None else None
    sync_res = await wf_approval_svc.apply_domain_decision_sync(
        db,
        prep,
        tenant_id=tenant_id,
        decision=decision,
        reason=reason,
        actor=actor,
        output_ref_json=output_ref,
    )
    await db.commit()
    if sync_res is not None and sync_res.should_wakeup:
        await wakeup_bus.publish_wakeup(job_id=sync_res.run.id, tenant_id=tenant_id)
    return result
