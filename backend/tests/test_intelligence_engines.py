"""Intelligence engines tests: intent, clustering, cannibalization, gaps, scoring."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.repositories import (
    ContentPageRepository,
    DiscoveredPageInput,
    IntelligenceRepository,
    KeywordRepository,
    SiteRepository,
)
from icpe.security import CredentialVault
from icpe.services import (
    AnalysisService,
    ApprovalService,
    ClusteringService,
    IntentService,
    MappingService,
    classify_text_intent,
    compute_opportunity_score,
)


def test_persian_intent_classifier_and_scoring() -> None:
    assert classify_text_intent("خرید کفش کوهنوردی").intent == "transactional"
    assert classify_text_intent("بهترین کفش کوهنوردی").intent == "commercial"
    assert classify_text_intent("راهنمای انتخاب کفش کوهنوردی").intent == "informational"
    assert classify_text_intent("فروشگاه آلفا", brand_hint="آلفا").intent == "navigational"

    score, breakdown = compute_opportunity_score(
        impressions=1200,
        clicks=12,
        ctr_percent=1.0,
        avg_position=8.5,
        intent="transactional",
        has_primary_page=False,
    )
    assert 60.0 <= score <= 100.0
    assert breakdown["coverage_gap"] == 8.0


@pytest.mark.asyncio
async def test_clustering_cannibalization_gap_and_approval_flow(
    db_session: AsyncSession,
) -> None:
    site_repo = SiteRepository(CredentialVault())
    content_repo = ContentPageRepository()
    kw_repo = KeywordRepository()
    intel_repo = IntelligenceRepository()

    site = await site_repo.create_site(
        db_session, tenant_id="t-intel", name="آلفا", domain="alpha.example"
    )
    p1, _ = await content_repo.upsert_page(
        db_session,
        tenant_id="t-intel",
        site_id=site.id,
        item=DiscoveredPageInput(
            external_id="1",
            content_type="post",
            wp_status="publish",
            url="https://alpha.example/p1/",
            canonical_url=None,
            slug="/p1",
            title="بررسی چادر مسافرتی",
            meta_description=None,
            excerpt=None,
            categories=[],
            tags=[],
            published_at=None,
            modified_at=None,
            focus_keyword=None,
            rank_math_meta={},
            rankmath_source="none",
        ),
    )
    p2, _ = await content_repo.upsert_page(
        db_session,
        tenant_id="t-intel",
        site_id=site.id,
        item=DiscoveredPageInput(
            external_id="2",
            content_type="post",
            wp_status="publish",
            url="https://alpha.example/p2/",
            canonical_url=None,
            slug="/p2",
            title="خرید چادر مسافرتی",
            meta_description=None,
            excerpt=None,
            categories=[],
            tags=[],
            published_at=None,
            modified_at=None,
            focus_keyword=None,
            rank_math_meta={},
            rankmath_source="none",
        ),
    )

    kw_cannibal, _ = await kw_repo.upsert_keyword(
        db_session, tenant_id="t-intel", site_id=site.id, keyword_text="خرید چادر مسافرتی"
    )
    kw_gap, _ = await kw_repo.upsert_keyword(
        db_session,
        tenant_id="t-intel",
        site_id=site.id,
        keyword_text="بهترین کیسه خواب زمستانی",
        source_name="gsc",
    )

    # Map kw_cannibal as primary on BOTH p1 and p2 -> triggers cannibalization
    map_svc = MappingService(content_repo=content_repo, keyword_repo=kw_repo)
    await map_svc.assign_keyword_to_page(
        db_session,
        tenant_id="t-intel",
        site_id=site.id,
        page_id=p1.id,
        keyword_id=kw_cannibal.id,
        role="primary",
        source="manual",
        confidence=1.0,
        review_status="approved",
        actor="tester",
    )
    await map_svc.assign_keyword_to_page(
        db_session,
        tenant_id="t-intel",
        site_id=site.id,
        page_id=p2.id,
        keyword_id=kw_cannibal.id,
        role="primary",
        source="manual",
        confidence=1.0,
        review_status="approved",
        actor="tester",
    )

    # Add GSC metrics: weak CTR on p1, high impressions on unassigned kw_gap
    await kw_repo.upsert_metric(
        db_session,
        tenant_id="t-intel",
        site_id=site.id,
        keyword_id=kw_cannibal.id,
        page_id=p1.id,
        source="gsc",
        metric_date=date(2026, 11, 15),
        period_start=date(2026, 11, 1),
        period_end=date(2026, 11, 15),
        clicks=5,
        impressions=500,
        ctr=1.0,
        avg_position=6.0,
    )
    await kw_repo.upsert_metric(
        db_session,
        tenant_id="t-intel",
        site_id=site.id,
        keyword_id=kw_gap.id,
        page_id=None,
        source="gsc",
        metric_date=date(2026, 11, 15),
        period_start=date(2026, 11, 1),
        period_end=date(2026, 11, 15),
        clicks=0,
        impressions=800,
        ctr=0.0,
        avg_position=14.0,
    )

    # Run Intent + Clustering + Analysis
    intent_svc = IntentService(keyword_repo=kw_repo, content_repo=content_repo)
    classified = await intent_svc.classify_site(
        db_session, tenant_id="t-intel", site_id=site.id, brand_hint="آلفا"
    )
    assert classified == 4  # 2 keywords + 2 pages

    cluster_svc = ClusteringService(keyword_repo=kw_repo, intel_repo=intel_repo)
    created_clusters = await cluster_svc.auto_cluster_unassigned(
        db_session, tenant_id="t-intel", site_id=site.id
    )
    assert created_clusters == 2

    # Merge the two clusters and then Undo
    clusters = await intel_repo.list_clusters(db_session, tenant_id="t-intel", site_id=site.id)
    await cluster_svc.merge_clusters(
        db_session,
        tenant_id="t-intel",
        site_id=site.id,
        cluster_ids=[c.id for c in clusters],
        name="کمپینگ",
        actor="tester",
    )
    assert (
        len(await intel_repo.list_clusters(db_session, tenant_id="t-intel", site_id=site.id)) == 1
    )
    await cluster_svc.undo_last(db_session, tenant_id="t-intel", site_id=site.id)
    assert (
        len(await intel_repo.list_clusters(db_session, tenant_id="t-intel", site_id=site.id)) == 2
    )

    analysis_svc = AnalysisService(content_repo=content_repo, keyword_repo=kw_repo)
    summary = await analysis_svc.run_site_analysis(db_session, tenant_id="t-intel", site_id=site.id)
    assert summary["cannibalization_issues"] == 1
    assert summary["content_gaps"] == 1
    assert summary["weak_pages"] == 1

    # Human approves one recommendation
    recs = await intel_repo.list_recommendations(db_session, tenant_id="t-intel", site_id=site.id)
    assert len(recs) == 3
    approval = ApprovalService()
    decided = await approval.decide_recommendation(
        db_session,
        tenant_id="t-intel",
        site_id=site.id,
        recommendation_id=recs[0].id,
        decision="approved",
        note="Confirmed by SEO lead",
        actor="seo-lead",
    )
    assert decided.approval_status == "approved"
    assert decided.approved_by == "seo-lead"
