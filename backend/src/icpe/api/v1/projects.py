"""CP-01 Content Projects & AI Content Briefs REST endpoints."""

from __future__ import annotations

from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai.exceptions import AIProviderError, BudgetExceededError, NoCompatibleProviderError
from icpe.api.deps import (
    get_content_project_repo,
    get_content_project_service,
    get_workflow_approval_service,
    get_workflow_wakeup_bus,
)
from icpe.db.models import ContentBrief, ContentProject, ContentProjectKeyword, Keyword
from icpe.repositories import ContentProjectRepository
from icpe.schemas.projects import (
    BriefContentSchema,
    BriefDecisionRequest,
    BriefUpdateRequest,
    ContentBriefRead,
    ContentProjectCreate,
    ContentProjectDetailRead,
    ContentProjectKeywordRead,
    ContentProjectRead,
    ProjectStatus,
)
from icpe.security import (
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    get_tenant_db,
    require_roles,
)
from icpe.services import BriefGenerationError, ContentProjectService, WorkflowApprovalService
from icpe.services.wp_wakeup import WordPressWakeupBus

router = APIRouter(prefix="/projects", tags=["projects"])


def _to_brief_read(b: ContentBrief) -> ContentBriefRead:
    cost_basis: Literal["measured", "estimated", "unknown"] = (
        cast(Literal["measured", "estimated", "unknown"], b.cost_basis)
        if b.cost_basis in ("measured", "estimated", "unknown")
        else "unknown"
    )
    brief_status: Literal["draft", "pending_approval", "approved", "rejected"] = (
        cast(Literal["draft", "pending_approval", "approved", "rejected"], b.status)
        if b.status in ("draft", "pending_approval", "approved", "rejected")
        else "draft"
    )
    return ContentBriefRead(
        id=b.id,
        project_id=b.project_id,
        site_id=b.site_id,
        tenant_id=b.tenant_id,
        version=b.version,
        status=brief_status,
        eligible_for_production=b.eligible_for_production,
        brief=BriefContentSchema.model_validate(b.brief_json),
        ai_provider_name=b.ai_provider_name,
        ai_model_key=b.ai_model_key,
        ai_correlation_id=b.ai_correlation_id,
        input_tokens=b.input_tokens,
        output_tokens=b.output_tokens,
        measured_cost_usd=b.measured_cost_usd,
        estimated_cost_usd=b.estimated_cost_usd,
        cost_basis=cost_basis,
        submitted_by=b.submitted_by,
        submitted_at=b.submitted_at,
        reviewed_by=b.reviewed_by,
        reviewed_at=b.reviewed_at,
        decision_note=b.decision_note,
        created_at=b.created_at,
        updated_at=b.updated_at,
    )


def _to_keyword_reads(
    links: list[tuple[ContentProjectKeyword, Keyword]],
) -> list[ContentProjectKeywordRead]:
    return [
        ContentProjectKeywordRead(
            id=lnk.id,
            keyword_id=kw.id,
            keyword=kw.display_keyword,
            role="primary" if lnk.role == "primary" else "secondary",
        )
        for lnk, kw in links
    ]


def _to_project_read(
    p: ContentProject,
    links: list[tuple[ContentProjectKeyword, Keyword]],
    briefs: list[ContentBrief],
) -> ContentProjectRead:
    proj_status: ProjectStatus = (
        cast(ProjectStatus, p.status)
        if p.status in ("draft", "brief_generated", "in_review", "approved", "rejected")
        else "draft"
    )
    return ContentProjectRead(
        id=p.id,
        site_id=p.site_id,
        tenant_id=p.tenant_id,
        title=p.title,
        slug=p.slug,
        status=proj_status,
        language=p.language,
        created_by=p.created_by,
        approved_brief_id=p.approved_brief_id,
        approved_article_id=p.approved_article_id,
        keywords=_to_keyword_reads(links),
        latest_brief=_to_brief_read(briefs[0]) if briefs else None,
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


@router.get("", response_model=list[ContentProjectRead])
async def list_projects(
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    site_id: Annotated[str | None, Query()] = None,
    status_filter: Annotated[ProjectStatus | None, Query(alias="status")] = None,
) -> list[ContentProjectRead]:
    projects = await repo.list_projects(
        db, tenant_id=ctx.tenant_id, site_id=site_id, status=status_filter
    )
    pids = [p.id for p in projects]
    all_links = await repo.list_project_keywords(db, tenant_id=ctx.tenant_id, project_ids=pids)
    all_briefs = await repo.list_briefs_for_projects(db, tenant_id=ctx.tenant_id, project_ids=pids)

    links_by_pid: dict[str, list[tuple[ContentProjectKeyword, Keyword]]] = {}
    for lnk, kw in all_links:
        links_by_pid.setdefault(lnk.project_id, []).append((lnk, kw))

    briefs_by_pid: dict[str, list[ContentBrief]] = {}
    for brf in all_briefs:
        briefs_by_pid.setdefault(brf.project_id, []).append(brf)

    return [
        _to_project_read(p, links_by_pid.get(p.id, []), briefs_by_pid.get(p.id, []))
        for p in projects
    ]


@router.post("", response_model=ContentProjectRead, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ContentProjectCreate,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[ContentProjectService, Depends(get_content_project_service)],
) -> ContentProjectRead:
    project, links = await svc.create_project(
        db,
        tenant_id=ctx.tenant_id,
        site_id=body.site_id,
        title=body.title,
        slug=body.slug,
        language=body.language,
        keyword_ids=body.keyword_ids,
        primary_keyword_id=body.primary_keyword_id,
        actor=ctx.actor,
    )
    await db.commit()
    return _to_project_read(project, links, [])


@router.get("/{project_id}", response_model=ContentProjectDetailRead)
async def get_project(
    project_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
) -> ContentProjectDetailRead:
    project = await repo.get_project(db, tenant_id=ctx.tenant_id, project_id=project_id)
    links = await repo.list_project_keywords(db, tenant_id=ctx.tenant_id, project_ids=[project.id])
    briefs = await repo.list_briefs_for_projects(
        db, tenant_id=ctx.tenant_id, project_ids=[project.id]
    )
    base = _to_project_read(project, links, briefs)
    return ContentProjectDetailRead(
        **base.model_dump(),
        briefs=[_to_brief_read(b) for b in briefs],
    )


@router.post(
    "/{project_id}/briefs/generate",
    response_model=ContentBriefRead,
    status_code=status.HTTP_201_CREATED,
)
async def generate_brief(
    project_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[ContentProjectService, Depends(get_content_project_service)],
) -> ContentBriefRead:
    try:
        brief = await svc.generate_brief(
            db, tenant_id=ctx.tenant_id, project_id=project_id, actor=ctx.actor
        )
    except BudgetExceededError as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except NoCompatibleProviderError as exc:
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except (AIProviderError, BriefGenerationError) as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await db.commit()
    return _to_brief_read(brief)


@router.patch("/{project_id}/briefs/{brief_id}", response_model=ContentBriefRead)
async def update_brief(
    project_id: str,
    brief_id: str,
    body: BriefUpdateRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[ContentProjectService, Depends(get_content_project_service)],
) -> ContentBriefRead:
    brief = await svc.update_brief(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        brief_id=brief_id,
        brief_content=body.brief,
        actor=ctx.actor,
    )
    await db.commit()
    return _to_brief_read(brief)


@router.post("/{project_id}/briefs/{brief_id}/submit", response_model=ContentBriefRead)
async def submit_brief(
    project_id: str,
    brief_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[ContentProjectService, Depends(get_content_project_service)],
) -> ContentBriefRead:
    brief = await svc.submit_for_approval(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        brief_id=brief_id,
        actor=ctx.actor,
    )
    await db.commit()
    return _to_brief_read(brief)


@router.post("/{project_id}/briefs/{brief_id}/decide", response_model=ContentBriefRead)
async def decide_brief(
    project_id: str,
    brief_id: str,
    body: BriefDecisionRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[ContentProjectService, Depends(get_content_project_service)],
    wf_approval_svc: Annotated[WorkflowApprovalService, Depends(get_workflow_approval_service)],
    wakeup_bus: Annotated[WordPressWakeupBus, Depends(get_workflow_wakeup_bus)],
) -> ContentBriefRead:
    prep = await wf_approval_svc.prepare_domain_decision_sync(
        db,
        tenant_id=ctx.tenant_id,
        target_type="brief",
        target_id=brief_id,
        project_id=project_id,
        actor_role=ctx.role,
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
    brief = await svc.decide_brief(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        brief_id=brief_id,
        decision=body.decision,
        note=body.note,
        actor=ctx.actor,
    )
    sync_res = await wf_approval_svc.apply_domain_decision_sync(
        db,
        prep,
        tenant_id=ctx.tenant_id,
        decision=body.decision,
        reason=body.note,
        actor=ctx.actor,
    )
    await db.commit()
    if sync_res is not None and sync_res.should_wakeup:
        await wakeup_bus.publish_wakeup(job_id=sync_res.run.id, tenant_id=ctx.tenant_id)
    return _to_brief_read(brief)
