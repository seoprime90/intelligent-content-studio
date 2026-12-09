"""CP-02 Article Generation & Immutable Article Revisions REST endpoints."""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai.exceptions import AIProviderError, BudgetExceededError, NoCompatibleProviderError
from icpe.api.deps import (
    get_article_repo,
    get_article_service,
    get_content_project_repo,
    get_workflow_approval_service,
    get_workflow_wakeup_bus,
)
from icpe.db.models import Article
from icpe.repositories import ArticleRepository, ContentProjectRepository
from icpe.schemas.articles import (
    ArticleDecisionRequest,
    ArticleRead,
    ArticleStatus,
    ArticleUpdateRequest,
    GutenbergBlock,
)
from icpe.schemas.projects import CostBasis
from icpe.security import (
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    get_tenant_db,
    require_roles,
)
from icpe.services import ArticleGenerationError, ArticleService, WorkflowApprovalService
from icpe.services.wp_wakeup import WordPressWakeupBus

router = APIRouter(prefix="/projects/{project_id}/articles", tags=["articles"])

_BLOCKS_ADAPTER = TypeAdapter(list[GutenbergBlock])


def _to_article_read(a: Article) -> ArticleRead:
    cost_basis: CostBasis = (
        cast(CostBasis, a.cost_basis)
        if a.cost_basis in ("measured", "estimated", "unknown")
        else "unknown"
    )
    art_status: ArticleStatus = (
        cast(ArticleStatus, a.status)
        if a.status in ("draft", "pending_approval", "approved", "rejected")
        else "draft"
    )
    return ArticleRead(
        id=a.id,
        project_id=a.project_id,
        site_id=a.site_id,
        tenant_id=a.tenant_id,
        brief_id=a.brief_id,
        version=a.version,
        status=art_status,
        ready_for_handoff=a.ready_for_handoff,
        title=a.title,
        slug=a.slug,
        excerpt=a.excerpt,
        language=a.language,
        blocks=_BLOCKS_ADAPTER.validate_python(a.blocks_json),
        serialized_html=a.serialized_html,
        word_count=a.word_count,
        ai_provider_name=a.ai_provider_name,
        ai_model_key=a.ai_model_key,
        ai_correlation_id=a.ai_correlation_id,
        input_tokens=a.input_tokens,
        output_tokens=a.output_tokens,
        measured_cost_usd=a.measured_cost_usd,
        estimated_cost_usd=a.estimated_cost_usd,
        cost_basis=cost_basis,
        submitted_by=a.submitted_by,
        submitted_at=a.submitted_at,
        reviewed_by=a.reviewed_by,
        reviewed_at=a.reviewed_at,
        decision_note=a.decision_note,
        created_at=a.created_at,
        updated_at=a.updated_at,
    )


@router.get("", response_model=list[ArticleRead])
async def list_articles(
    project_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    article_repo: Annotated[ArticleRepository, Depends(get_article_repo)],
) -> list[ArticleRead]:
    await project_repo.get_project(db, tenant_id=ctx.tenant_id, project_id=project_id)
    rows = await article_repo.list_articles(db, tenant_id=ctx.tenant_id, project_id=project_id)
    return [_to_article_read(r) for r in rows]


@router.get("/{article_id}", response_model=ArticleRead)
async def get_article(
    project_id: str,
    article_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    article_repo: Annotated[ArticleRepository, Depends(get_article_repo)],
) -> ArticleRead:
    await project_repo.get_project(db, tenant_id=ctx.tenant_id, project_id=project_id)
    row = await article_repo.get_article(
        db, tenant_id=ctx.tenant_id, project_id=project_id, article_id=article_id
    )
    return _to_article_read(row)


@router.post("/generate", response_model=ArticleRead, status_code=status.HTTP_201_CREATED)
async def generate_article(
    project_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[ArticleService, Depends(get_article_service)],
) -> ArticleRead:
    try:
        article = await svc.generate_article(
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
    except (AIProviderError, ArticleGenerationError) as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await db.commit()
    return _to_article_read(article)


@router.patch("/{article_id}", response_model=ArticleRead)
async def update_article(
    project_id: str,
    article_id: str,
    body: ArticleUpdateRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[ArticleService, Depends(get_article_service)],
) -> ArticleRead:
    article = await svc.update_article(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        article_id=article_id,
        body=body,
        actor=ctx.actor,
    )
    await db.commit()
    return _to_article_read(article)


@router.post("/{article_id}/submit", response_model=ArticleRead)
async def submit_article(
    project_id: str,
    article_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[ArticleService, Depends(get_article_service)],
) -> ArticleRead:
    article = await svc.submit_for_approval(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        article_id=article_id,
        actor=ctx.actor,
    )
    await db.commit()
    return _to_article_read(article)


@router.post("/{article_id}/decide", response_model=ArticleRead)
async def decide_article(
    project_id: str,
    article_id: str,
    body: ArticleDecisionRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[ArticleService, Depends(get_article_service)],
    wf_approval_svc: Annotated[WorkflowApprovalService, Depends(get_workflow_approval_service)],
    wakeup_bus: Annotated[WordPressWakeupBus, Depends(get_workflow_wakeup_bus)],
) -> ArticleRead:
    prep = await wf_approval_svc.prepare_domain_decision_sync(
        db,
        tenant_id=ctx.tenant_id,
        target_type="article",
        target_id=article_id,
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
    article = await svc.decide_article(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        article_id=article_id,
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
    return _to_article_read(article)
