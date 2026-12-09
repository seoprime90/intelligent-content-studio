"""CP-03 AI SEO Enrichment, Hybrid Linking, Validation & Trusted Sources REST endpoints."""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai.exceptions import AIProviderError, BudgetExceededError, NoCompatibleProviderError
from icpe.api.deps import (
    get_article_repo,
    get_content_project_repo,
    get_seo_enrichment_service,
    get_seo_repo,
    get_site_repo,
    get_trusted_source_repo,
    get_workflow_approval_service,
    get_workflow_wakeup_bus,
)
from icpe.db.models import ArticleSeoEnrichment, TrustedExternalSource
from icpe.repositories import (
    ArticleRepository,
    ContentProjectRepository,
    SeoEnrichmentRepository,
    SiteRepository,
    TrustedSourceRepository,
)
from icpe.schemas.projects import CostBasis
from icpe.schemas.seo import (
    ArticleSeoEnrichmentRead,
    ExternalLinkItem,
    InternalLinkItem,
    LinkSuggestionsRequest,
    RobotsDirective,
    SeoDecisionRequest,
    SeoEnrichmentStatus,
    SeoEnrichmentUpdateRequest,
    SeoGenerateRequest,
    SeoLinkDecisionsRequest,
    SeoValidationCheck,
    SeoValidationReport,
    TrustedExternalSourceCreate,
    TrustedExternalSourceRead,
)
from icpe.security import (
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    get_tenant_db,
    require_roles,
)
from icpe.services import SeoEnrichmentService, SeoGenerationError, WorkflowApprovalService
from icpe.services.wp_wakeup import WordPressWakeupBus

seo_router = APIRouter(
    prefix="/projects/{project_id}/articles/{article_id}/seo",
    tags=["seo"],
)
trusted_sources_router = APIRouter(
    prefix="/sites/{site_id}/trusted-sources",
    tags=["seo"],
)

_ROBOTS_ADAPTER = TypeAdapter(RobotsDirective)
_INTERNAL_LINKS_ADAPTER = TypeAdapter(list[InternalLinkItem])
_EXTERNAL_LINKS_ADAPTER = TypeAdapter(list[ExternalLinkItem])
_CHECKS_ADAPTER = TypeAdapter(list[SeoValidationCheck])


def _to_seo_read(item: ArticleSeoEnrichment) -> ArticleSeoEnrichmentRead:
    cost_basis: CostBasis = (
        cast(CostBasis, item.cost_basis)
        if item.cost_basis in ("measured", "estimated", "unknown")
        else "unknown"
    )
    seo_status: SeoEnrichmentStatus = (
        cast(SeoEnrichmentStatus, item.status)
        if item.status in ("draft", "pending_approval", "approved", "rejected")
        else "draft"
    )
    return ArticleSeoEnrichmentRead(
        id=item.id,
        project_id=item.project_id,
        site_id=item.site_id,
        tenant_id=item.tenant_id,
        article_id=item.article_id,
        version=item.version,
        status=seo_status,
        ready_for_handoff=item.ready_for_handoff,
        seo_title=item.seo_title,
        meta_description=item.meta_description,
        slug=item.slug,
        canonical_url=item.canonical_url,
        robots=_ROBOTS_ADAPTER.validate_python(item.robots_json or {}),
        focus_keyword=item.focus_keyword,
        secondary_keywords=[str(x) for x in (item.secondary_keywords_json or [])],
        internal_links=_INTERNAL_LINKS_ADAPTER.validate_python(item.internal_links_json or []),
        external_links=_EXTERNAL_LINKS_ADAPTER.validate_python(item.external_links_json or []),
        structured_data=item.schema_json or {},
        rank_math_payload=item.rank_math_payload_json or {},
        seo_score=item.seo_score,
        validation_results=_CHECKS_ADAPTER.validate_python(item.validation_results_json or []),
        validation_passed=item.validation_passed,
        ai_provider_name=item.ai_provider_name,
        ai_model_key=item.ai_model_key,
        ai_correlation_id=item.ai_correlation_id,
        input_tokens=item.input_tokens,
        output_tokens=item.output_tokens,
        measured_cost_usd=item.measured_cost_usd,
        estimated_cost_usd=item.estimated_cost_usd,
        cost_basis=cost_basis,
        submitted_by=item.submitted_by,
        submitted_at=item.submitted_at,
        reviewed_by=item.reviewed_by,
        reviewed_at=item.reviewed_at,
        decision_note=item.decision_note,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def _to_trusted_source_read(src: TrustedExternalSource) -> TrustedExternalSourceRead:
    return TrustedExternalSourceRead(
        id=src.id,
        tenant_id=src.tenant_id,
        site_id=src.site_id,
        domain=src.domain,
        label=src.label,
        category=src.category,
        language=src.language,
        is_active=src.is_active,
        created_at=src.created_at,
        updated_at=src.updated_at,
    )


@seo_router.get("", response_model=list[ArticleSeoEnrichmentRead])
async def list_seo_enrichments(
    project_id: str,
    article_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    article_repo: Annotated[ArticleRepository, Depends(get_article_repo)],
    seo_repo: Annotated[SeoEnrichmentRepository, Depends(get_seo_repo)],
) -> list[ArticleSeoEnrichmentRead]:
    await project_repo.get_project(db, tenant_id=ctx.tenant_id, project_id=project_id)
    await article_repo.get_article(
        db, tenant_id=ctx.tenant_id, project_id=project_id, article_id=article_id
    )
    rows = await seo_repo.list_enrichments(
        db, tenant_id=ctx.tenant_id, project_id=project_id, article_id=article_id
    )
    return [_to_seo_read(r) for r in rows]


@seo_router.get("/{seo_id}", response_model=ArticleSeoEnrichmentRead)
async def get_seo_enrichment(
    project_id: str,
    article_id: str,
    seo_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    article_repo: Annotated[ArticleRepository, Depends(get_article_repo)],
    seo_repo: Annotated[SeoEnrichmentRepository, Depends(get_seo_repo)],
) -> ArticleSeoEnrichmentRead:
    await project_repo.get_project(db, tenant_id=ctx.tenant_id, project_id=project_id)
    await article_repo.get_article(
        db, tenant_id=ctx.tenant_id, project_id=project_id, article_id=article_id
    )
    row = await seo_repo.get_enrichment(
        db, tenant_id=ctx.tenant_id, project_id=project_id, article_id=article_id, seo_id=seo_id
    )
    return _to_seo_read(row)


@seo_router.post(
    "/generate", response_model=ArticleSeoEnrichmentRead, status_code=status.HTTP_201_CREATED
)
async def generate_seo_enrichment(
    project_id: str,
    article_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[SeoEnrichmentService, Depends(get_seo_enrichment_service)],
    body: SeoGenerateRequest | None = None,
) -> ArticleSeoEnrichmentRead:
    req = body or SeoGenerateRequest()
    try:
        item = await svc.generate_enrichment(
            db,
            tenant_id=ctx.tenant_id,
            project_id=project_id,
            article_id=article_id,
            actor=ctx.actor,
            include_ai_links=req.include_ai_links,
            custom_focus_keyword=req.custom_focus_keyword,
        )
    except BudgetExceededError as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except NoCompatibleProviderError as exc:
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except (AIProviderError, SeoGenerationError) as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await db.commit()
    return _to_seo_read(item)


@seo_router.patch("/{seo_id}", response_model=ArticleSeoEnrichmentRead)
async def update_seo_enrichment(
    project_id: str,
    article_id: str,
    seo_id: str,
    body: SeoEnrichmentUpdateRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[SeoEnrichmentService, Depends(get_seo_enrichment_service)],
) -> ArticleSeoEnrichmentRead:
    item = await svc.update_enrichment(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        article_id=article_id,
        seo_id=seo_id,
        body=body,
        actor=ctx.actor,
    )
    await db.commit()
    return _to_seo_read(item)


@seo_router.post(
    "/{seo_id}/internal-links/suggest",
    response_model=ArticleSeoEnrichmentRead,
    status_code=status.HTTP_201_CREATED,
)
async def suggest_internal_links(
    project_id: str,
    article_id: str,
    seo_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[SeoEnrichmentService, Depends(get_seo_enrichment_service)],
    body: LinkSuggestionsRequest | None = None,
) -> ArticleSeoEnrichmentRead:
    req = body or LinkSuggestionsRequest()
    try:
        item = await svc.suggest_internal_links(
            db,
            tenant_id=ctx.tenant_id,
            project_id=project_id,
            article_id=article_id,
            seo_id=seo_id,
            max_suggestions=req.max_suggestions,
            actor=ctx.actor,
        )
    except BudgetExceededError as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except NoCompatibleProviderError as exc:
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except (AIProviderError, SeoGenerationError) as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await db.commit()
    return _to_seo_read(item)


@seo_router.post(
    "/{seo_id}/external-links/suggest",
    response_model=ArticleSeoEnrichmentRead,
    status_code=status.HTTP_201_CREATED,
)
async def suggest_external_links(
    project_id: str,
    article_id: str,
    seo_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[SeoEnrichmentService, Depends(get_seo_enrichment_service)],
    body: LinkSuggestionsRequest | None = None,
) -> ArticleSeoEnrichmentRead:
    req = body or LinkSuggestionsRequest()
    try:
        item = await svc.suggest_external_links(
            db,
            tenant_id=ctx.tenant_id,
            project_id=project_id,
            article_id=article_id,
            seo_id=seo_id,
            max_suggestions=req.max_suggestions,
            actor=ctx.actor,
        )
    except BudgetExceededError as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except NoCompatibleProviderError as exc:
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except (AIProviderError, SeoGenerationError) as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await db.commit()
    return _to_seo_read(item)


@seo_router.post(
    "/{seo_id}/links/decide",
    response_model=ArticleSeoEnrichmentRead,
    status_code=status.HTTP_201_CREATED,
)
async def decide_seo_links(
    project_id: str,
    article_id: str,
    seo_id: str,
    body: SeoLinkDecisionsRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[SeoEnrichmentService, Depends(get_seo_enrichment_service)],
    wf_approval_svc: Annotated[WorkflowApprovalService, Depends(get_workflow_approval_service)],
    wakeup_bus: Annotated[WordPressWakeupBus, Depends(get_workflow_wakeup_bus)],
) -> ArticleSeoEnrichmentRead:
    prep = await wf_approval_svc.prepare_domain_decision_sync(
        db,
        tenant_id=ctx.tenant_id,
        target_type="seo_links",
        target_id=seo_id,
        project_id=project_id,
        article_id=article_id,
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
    item = await svc.decide_links(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        article_id=article_id,
        seo_id=seo_id,
        decisions=body.decisions,
        actor=ctx.actor,
    )
    sync_res = await wf_approval_svc.apply_domain_decision_sync(
        db,
        prep,
        tenant_id=ctx.tenant_id,
        decision="approved",
        reason=None,
        actor=ctx.actor,
        output_ref_json={"seo_enrichment_id": item.id, "seo_version": item.version},
    )
    await db.commit()
    if sync_res is not None and sync_res.should_wakeup:
        await wakeup_bus.publish_wakeup(job_id=sync_res.run.id, tenant_id=ctx.tenant_id)
    return _to_seo_read(item)


@seo_router.post("/{seo_id}/validate", response_model=SeoValidationReport)
async def validate_seo_enrichment_endpoint(
    project_id: str,
    article_id: str,
    seo_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[SeoEnrichmentService, Depends(get_seo_enrichment_service)],
) -> SeoValidationReport:
    return await svc.validate_enrichment_record(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        article_id=article_id,
        seo_id=seo_id,
    )


@seo_router.post("/{seo_id}/submit", response_model=ArticleSeoEnrichmentRead)
async def submit_seo_enrichment(
    project_id: str,
    article_id: str,
    seo_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[SeoEnrichmentService, Depends(get_seo_enrichment_service)],
) -> ArticleSeoEnrichmentRead:
    item = await svc.submit_for_approval(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        article_id=article_id,
        seo_id=seo_id,
        actor=ctx.actor,
    )
    await db.commit()
    return _to_seo_read(item)


@seo_router.post("/{seo_id}/decide", response_model=ArticleSeoEnrichmentRead)
async def decide_seo_enrichment(
    project_id: str,
    article_id: str,
    seo_id: str,
    body: SeoDecisionRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    svc: Annotated[SeoEnrichmentService, Depends(get_seo_enrichment_service)],
    wf_approval_svc: Annotated[WorkflowApprovalService, Depends(get_workflow_approval_service)],
    wakeup_bus: Annotated[WordPressWakeupBus, Depends(get_workflow_wakeup_bus)],
) -> ArticleSeoEnrichmentRead:
    prep = await wf_approval_svc.prepare_domain_decision_sync(
        db,
        tenant_id=ctx.tenant_id,
        target_type="seo_enrichment",
        target_id=seo_id,
        project_id=project_id,
        article_id=article_id,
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
    item = await svc.decide_enrichment(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        article_id=article_id,
        seo_id=seo_id,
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
    return _to_seo_read(item)


@trusted_sources_router.get("", response_model=list[TrustedExternalSourceRead])
async def list_trusted_sources(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    source_repo: Annotated[TrustedSourceRepository, Depends(get_trusted_source_repo)],
) -> list[TrustedExternalSourceRead]:
    await site_repo.get_site(db, tenant_id=ctx.tenant_id, site_id=site_id)
    rows = await source_repo.list_sources(
        db, tenant_id=ctx.tenant_id, site_id=site_id, active_only=True
    )
    return [_to_trusted_source_read(r) for r in rows]


@trusted_sources_router.post(
    "", response_model=TrustedExternalSourceRead, status_code=status.HTTP_201_CREATED
)
async def create_trusted_source(
    site_id: str,
    body: TrustedExternalSourceCreate,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    source_repo: Annotated[TrustedSourceRepository, Depends(get_trusted_source_repo)],
) -> TrustedExternalSourceRead:
    await site_repo.get_site(db, tenant_id=ctx.tenant_id, site_id=site_id)
    src = await source_repo.create_source(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        domain=body.domain,
        label=body.label,
        category=body.category,
        language=body.language,
    )
    await db.commit()
    return _to_trusted_source_read(src)


@trusted_sources_router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_trusted_source(
    site_id: str,
    source_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    source_repo: Annotated[TrustedSourceRepository, Depends(get_trusted_source_repo)],
) -> Response:
    await site_repo.get_site(db, tenant_id=ctx.tenant_id, site_id=site_id)
    await source_repo.delete_source(
        db, tenant_id=ctx.tenant_id, site_id=site_id, source_id=source_id
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
