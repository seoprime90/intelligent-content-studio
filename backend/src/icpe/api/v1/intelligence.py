"""Intelligence endpoints: Dashboard, Analysis, Recommendations (HITL), and Domain Events."""

from __future__ import annotations

from collections import defaultdict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import (
    get_analysis_service,
    get_approval_service,
    get_content_repo,
    get_intel_repo,
    get_keyword_repo,
    get_site_repo,
    get_workflow_approval_service,
    get_workflow_wakeup_bus,
)
from icpe.api.v1.sync import to_sync_job_read
from icpe.repositories import (
    ContentPageRepository,
    IntelligenceRepository,
    KeywordRepository,
    SiteRepository,
)
from icpe.schemas.intelligence import (
    AnalysisResultRead,
    DomainEventRead,
    RecommendationDecisionRequest,
    RecommendationRead,
    SiteDashboardSummaryRead,
)
from icpe.security import (
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    get_tenant_db,
    require_roles,
)
from icpe.services import (
    AnalysisService,
    ApprovalService,
    WorkflowApprovalService,
)
from icpe.services.wp_wakeup import WordPressWakeupBus

router = APIRouter(prefix="/sites/{site_id}/intelligence", tags=["intelligence"])


@router.get("/dashboard", response_model=SiteDashboardSummaryRead)
async def get_site_dashboard(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
) -> SiteDashboardSummaryRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    pages = await content_repo.list_pages(db, tenant_id=ctx.tenant_id, site_id=site_id)
    keywords = await keyword_repo.list_keywords(db, tenant_id=ctx.tenant_id, site_id=site_id)
    clusters = await intel_repo.list_clusters(db, tenant_id=ctx.tenant_id, site_id=site_id)
    metrics = await keyword_repo.list_metrics(db, tenant_id=ctx.tenant_id, site_id=site_id)
    recs = await intel_repo.list_recommendations(db, tenant_id=ctx.tenant_id, site_id=site_id)
    jobs = await intel_repo.list_sync_jobs(db, tenant_id=ctx.tenant_id, site_id=site_id)

    # Aggregate GSC trend by date
    by_date: dict[str, dict[str, float]] = defaultdict(
        lambda: {"clicks": 0.0, "impressions": 0.0, "pos_sum": 0.0, "count": 0.0}
    )
    for m in metrics:
        d = m.metric_date.isoformat()
        by_date[d]["clicks"] += m.clicks
        by_date[d]["impressions"] += m.impressions
        by_date[d]["pos_sum"] += m.avg_position * max(1, m.impressions)
        by_date[d]["count"] += max(1, m.impressions)

    trend = []
    for dt_str in sorted(by_date.keys()):
        agg = by_date[dt_str]
        impr = int(agg["impressions"])
        clk = int(agg["clicks"])
        trend.append(
            {
                "date": dt_str,
                "clicks": clk,
                "impressions": impr,
                "ctr": round((clk / impr) * 100.0, 2) if impr > 0 else 0.0,
                "position": round(agg["pos_sum"] / agg["count"], 1) if agg["count"] > 0 else 0.0,
            }
        )

    kpis = {
        "indexed_pages": len([p for p in pages if p.wp_status == "publish"]),
        "keywords": len(keywords),
        "clusters": len(clusters),
        "content_opportunities": len([r for r in recs if r.rec_type == "new_content"]),
        "update_opportunities": len([r for r in recs if r.rec_type == "update_content"]),
        "cannibalization_issues": len([r for r in recs if r.rec_type == "resolve_cannibalization"]),
    }

    return SiteDashboardSummaryRead(
        site_id=site_id,
        tenant_id=ctx.tenant_id,
        kpis=kpis,
        trend=trend,
        recent_syncs=[to_sync_job_read(j) for j in jobs[:10]],
        top_opportunities=[
            RecommendationRead(
                id=r.id,
                site_id=r.site_id,
                tenant_id=r.tenant_id,
                rec_type=r.rec_type,
                target_keyword_id=r.target_keyword_id,
                target_page_id=r.target_page_id,
                title=r.title,
                rationale=r.rationale,
                suggested_action=r.suggested_action_json or {},
                origin=r.origin,
                confidence=r.confidence,
                approval_status=r.approval_status,
                approved_by=r.approved_by,
                approved_at=r.approved_at,
                decision_note=r.decision_note,
                created_at=r.created_at,
            )
            for r in recs[:15]
        ],
    )


@router.post("/analyze", response_model=dict[str, int])
async def run_analysis(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    analysis_svc: Annotated[AnalysisService, Depends(get_analysis_service)],
) -> dict[str, int]:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    summary = await analysis_svc.run_site_analysis(
        db, tenant_id=ctx.tenant_id, site_id=site_id, actor=ctx.actor
    )
    await db.commit()
    return summary


@router.get("/results", response_model=list[AnalysisResultRead])
async def list_analysis_results(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
    analysis_type: str | None = None,
) -> list[AnalysisResultRead]:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    rows = await intel_repo.list_analysis_results(
        db, tenant_id=ctx.tenant_id, site_id=site_id, analysis_type=analysis_type
    )
    return [
        AnalysisResultRead(
            id=r.id,
            site_id=r.site_id,
            tenant_id=r.tenant_id,
            analysis_type=r.analysis_type,
            subject_type=r.subject_type,
            subject_id=r.subject_id,
            severity=r.severity,
            score=r.score,
            title=r.title,
            summary=r.summary,
            evidence=r.evidence_json or {},
            source_basis=r.source_basis,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.get("/recommendations", response_model=list[RecommendationRead])
async def list_recommendations(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
) -> list[RecommendationRead]:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    rows = await intel_repo.list_recommendations(db, tenant_id=ctx.tenant_id, site_id=site_id)
    return [
        RecommendationRead(
            id=r.id,
            site_id=r.site_id,
            tenant_id=r.tenant_id,
            rec_type=r.rec_type,
            target_keyword_id=r.target_keyword_id,
            target_page_id=r.target_page_id,
            title=r.title,
            rationale=r.rationale,
            suggested_action=r.suggested_action_json or {},
            origin=r.origin,
            confidence=r.confidence,
            approval_status=r.approval_status,
            approved_by=r.approved_by,
            approved_at=r.approved_at,
            decision_note=r.decision_note,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.post("/recommendations/{recommendation_id}/decide", response_model=RecommendationRead)
async def decide_recommendation(
    site_id: str,
    recommendation_id: str,
    body: RecommendationDecisionRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    approval_svc: Annotated[ApprovalService, Depends(get_approval_service)],
    wf_approval_svc: Annotated[WorkflowApprovalService, Depends(get_workflow_approval_service)],
    wakeup_bus: Annotated[WordPressWakeupBus, Depends(get_workflow_wakeup_bus)],
) -> RecommendationRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    prep = await wf_approval_svc.prepare_domain_decision_sync(
        db,
        tenant_id=ctx.tenant_id,
        target_type="recommendation",
        target_id=recommendation_id,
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
    r = await approval_svc.decide_recommendation(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        recommendation_id=recommendation_id,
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
    return RecommendationRead(
        id=r.id,
        site_id=r.site_id,
        tenant_id=r.tenant_id,
        rec_type=r.rec_type,
        target_keyword_id=r.target_keyword_id,
        target_page_id=r.target_page_id,
        title=r.title,
        rationale=r.rationale,
        suggested_action=r.suggested_action_json or {},
        origin=r.origin,
        confidence=r.confidence,
        approval_status=r.approval_status,
        approved_by=r.approved_by,
        approved_at=r.approved_at,
        decision_note=r.decision_note,
        created_at=r.created_at,
    )


@router.get("/events", response_model=list[DomainEventRead])
async def list_domain_events(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
) -> list[DomainEventRead]:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    evts = await intel_repo.list_events(db, tenant_id=ctx.tenant_id, site_id=site_id)
    return [
        DomainEventRead(
            id=e.id,
            site_id=e.site_id,
            tenant_id=e.tenant_id,
            event_type=e.event_type,
            aggregate_type=e.aggregate_type,
            aggregate_id=e.aggregate_id,
            payload=e.payload_json or {},
            actor=e.actor,
            occurred_at=e.occurred_at,
        )
        for e in evts
    ]
