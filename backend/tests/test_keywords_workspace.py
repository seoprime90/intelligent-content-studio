"""Backend tests for KI-01 Live Keyword Workspace."""

from __future__ import annotations

from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from icpe.db.models import (
    KeywordMetric,
    SearchIntentRecord,
    TopicCluster,
)
from icpe.repositories import (
    ContentPageRepository,
    DiscoveredPageInput,
    KeywordRepository,
    SiteRepository,
)
from icpe.security import CredentialVault, TenantContext, get_tenant_context
from icpe.services import MappingService


async def _seed_workspace(db: AsyncSession) -> dict[str, str]:
    tenant_id = "tenant-kw-ws"
    site_repo = SiteRepository(CredentialVault())
    content_repo = ContentPageRepository()
    kw_repo = KeywordRepository()
    mapping_svc = MappingService(content_repo=content_repo, keyword_repo=kw_repo)

    site = await site_repo.create_site(
        db, tenant_id=tenant_id, name="KW Workspace Site", domain="kw-ws.example"
    )
    page, _ = await content_repo.upsert_page(
        db,
        tenant_id=tenant_id,
        site_id=site.id,
        item=DiscoveredPageInput(
            external_id="101",
            content_type="post",
            wp_status="publish",
            url="https://kw-ws.example/guide/",
            canonical_url=None,
            slug="/guide",
            title="راهنمای خرید کفش کوهنوردی",
            meta_description=None,
            excerpt=None,
            categories=["راهنما"],
            tags=[],
            published_at=None,
            modified_at=None,
            focus_keyword="کفش کوهنوردی",
            rank_math_meta={},
            rankmath_source="none",
        ),
    )

    cluster = TopicCluster(
        tenant_id=tenant_id,
        site_id=site.id,
        name="تجهیزات کوهنوردی",
        primary_topic="کفش و کوله",
        confidence=0.9,
        status="approved",
    )
    db.add(cluster)
    await db.flush()

    kw1, _ = await kw_repo.upsert_keyword(
        db, tenant_id=tenant_id, site_id=site.id, keyword_text="کفش کوهنوردی", status="tracked"
    )
    kw2, _ = await kw_repo.upsert_keyword(
        db, tenant_id=tenant_id, site_id=site.id, keyword_text="کوله پشتی سفر", status="new"
    )
    kw3, _ = await kw_repo.upsert_keyword(
        db, tenant_id=tenant_id, site_id=site.id, keyword_text="چادر مسافرتی", status="ignored"
    )

    kw1.cluster_id = cluster.id
    kw1.opportunity_score = 88.0
    kw1.opportunity_breakdown_json = {"impressions": 40.0, "position": 48.0}
    kw2.opportunity_score = 62.0
    kw3.opportunity_score = 15.0

    await mapping_svc.assign_keyword_to_page(
        db,
        tenant_id=tenant_id,
        site_id=site.id,
        page_id=page.id,
        keyword_id=kw1.id,
        role="primary",
        source="manual",
        confidence=1.0,
        review_status="approved",
        actor="tester",
    )
    await mapping_svc.assign_keyword_to_page(
        db,
        tenant_id=tenant_id,
        site_id=site.id,
        page_id=page.id,
        keyword_id=kw2.id,
        role="secondary",
        source="manual",
        confidence=0.8,
        review_status="suggested",
        actor="tester",
    )

    db.add_all(
        [
            SearchIntentRecord(
                tenant_id=tenant_id,
                site_id=site.id,
                target_type="keyword",
                target_id=kw1.id,
                suggested_intent="commercial",
                final_intent="commercial",
                confidence=0.9,
                explanation="Commercial modifier",
                evidence_json=[],
                review_state="approved",
            ),
            SearchIntentRecord(
                tenant_id=tenant_id,
                site_id=site.id,
                target_type="keyword",
                target_id=kw2.id,
                suggested_intent="informational",
                final_intent="informational",
                confidence=0.85,
                explanation="Informational query",
                evidence_json=[],
                review_state="suggested",
            ),
            KeywordMetric(
                tenant_id=tenant_id,
                site_id=site.id,
                keyword_id=kw1.id,
                page_id=page.id,
                metric_date=date(2026, 11, 15),
                period_start=date(2026, 11, 1),
                period_end=date(2026, 11, 28),
                clicks=120,
                impressions=2400,
                ctr=5.0,
                avg_position=4.5,
                source="gsc",
            ),
            KeywordMetric(
                tenant_id=tenant_id,
                site_id=site.id,
                keyword_id=kw2.id,
                page_id=page.id,
                metric_date=date(2026, 11, 15),
                period_start=date(2026, 11, 1),
                period_end=date(2026, 11, 28),
                clicks=15,
                impressions=800,
                ctr=1.88,
                avg_position=14.2,
                source="gsc",
            ),
        ]
    )
    await db.commit()
    return {
        "tenant_id": tenant_id,
        "site_id": site.id,
        "cluster_id": cluster.id,
        "kw1_id": kw1.id,
        "kw2_id": kw2.id,
        "kw3_id": kw3.id,
    }


@pytest.mark.asyncio
async def test_keyword_workspace_search_filter_sort_pagination_and_metrics(
    api_client: AsyncClient, db_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids = await _seed_workspace(session)

    headers = {"X-Tenant-Id": ids["tenant_id"], "X-User-Role": "editor"}
    base = f"/api/v1/sites/{ids['site_id']}/keywords"

    # Default sort (score desc) & pagination
    page1 = await api_client.get(base, params={"page": 1, "page_size": 2}, headers=headers)
    assert page1.status_code == 200
    d1 = page1.json()
    assert d1["total"] == 3
    assert [item["id"] for item in d1["items"]] == [ids["kw1_id"], ids["kw2_id"]]
    assert d1["items"][0]["cluster_name"] == "تجهیزات کوهنوردی"
    assert d1["items"][0]["intent"] == "commercial"
    assert d1["items"][0]["search_volume"] is None

    page2 = await api_client.get(base, params={"page": 2, "page_size": 2}, headers=headers)
    assert page2.status_code == 200
    assert [item["id"] for item in page2.json()["items"]] == [ids["kw3_id"]]

    # Search
    sr = await api_client.get(base, params={"search": "کوله"}, headers=headers)
    assert sr.status_code == 200
    assert [item["id"] for item in sr.json()["items"]] == [ids["kw2_id"]]

    # Intent filter
    ir = await api_client.get(base, params={"intent": "commercial"}, headers=headers)
    assert ir.status_code == 200
    assert [item["id"] for item in ir.json()["items"]] == [ids["kw1_id"]]

    # Association filter
    ar = await api_client.get(base, params={"association": "unassigned"}, headers=headers)
    assert ar.status_code == 200
    assert [item["id"] for item in ar.json()["items"]] == [ids["kw3_id"]]

    # Position band filter (4-10)
    br = await api_client.get(base, params={"position_band": "4-10"}, headers=headers)
    assert br.status_code == 200
    assert [item["id"] for item in br.json()["items"]] == [ids["kw1_id"]]

    # Cluster & status filters
    cr = await api_client.get(
        base, params={"cluster_id": ids["cluster_id"], "status": "tracked"}, headers=headers
    )
    assert cr.status_code == 200
    assert [item["id"] for item in cr.json()["items"]] == [ids["kw1_id"]]

    # Sort by clicks ascending: nulls (kw3) must remain last
    sort_res = await api_client.get(
        base, params={"sort_by": "clicks", "sort_dir": "asc"}, headers=headers
    )
    assert sort_res.status_code == 200
    assert [item["id"] for item in sort_res.json()["items"]] == [
        ids["kw2_id"],
        ids["kw1_id"],
        ids["kw3_id"],
    ]

    # Metrics history endpoint
    metrics_res = await api_client.get(f"{base}/{ids['kw1_id']}/metrics", headers=headers)
    assert metrics_res.status_code == 200
    pts = metrics_res.json()
    assert len(pts) == 1
    assert pts[0]["clicks"] == 120
    assert pts[0]["avg_position"] == 4.5


@pytest.mark.asyncio
async def test_keyword_workspace_tenant_isolation_and_rbac(
    api_client: AsyncClient, db_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids = await _seed_workspace(session)

    base = f"/api/v1/sites/{ids['site_id']}/keywords"

    # Cross-tenant isolation
    other_headers = {"X-Tenant-Id": "tenant-other", "X-User-Role": "admin"}
    assert (await api_client.get(base, headers=other_headers)).status_code == 404
    assert (
        await api_client.get(f"{base}/{ids['kw1_id']}/metrics", headers=other_headers)
    ).status_code == 404
    assert (
        await api_client.patch(
            f"{base}/{ids['kw1_id']}/status", json={"status": "ignored"}, headers=other_headers
        )
    ).status_code == 404

    # RBAC: viewer can read, cannot mutate status
    app = api_client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        tenant_id=ids["tenant_id"], actor="viewer-1", role="viewer", user_id="viewer-1"
    )
    try:
        assert (await api_client.get(base)).status_code == 200
        assert (await api_client.get(f"{base}/{ids['kw1_id']}/metrics")).status_code == 200
        assert (
            await api_client.patch(f"{base}/{ids['kw1_id']}/status", json={"status": "ignored"})
        ).status_code == 403
    finally:
        app.dependency_overrides.pop(get_tenant_context, None)

    # Editor can update status
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        tenant_id=ids["tenant_id"], actor="editor-1", role="editor", user_id="editor-1"
    )
    try:
        patch_res = await api_client.patch(
            f"{base}/{ids['kw1_id']}/status", json={"status": "ignored"}
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["status"] == "ignored"
    finally:
        app.dependency_overrides.pop(get_tenant_context, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("position", "expected_band"),
    [
        (3.5, "4-10"),
        (4.0, "4-10"),
        (10.0, "4-10"),
        (10.5, "11-20"),
        (11.0, "11-20"),
        (20.0, "11-20"),
        (20.1, "20+"),
    ],
)
async def test_keyword_workspace_position_band_boundaries(
    api_client: AsyncClient,
    db_engine: AsyncEngine,
    position: float,
    expected_band: str,
) -> None:
    tenant_id = "tenant-band"
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        site_repo = SiteRepository(CredentialVault())
        kw_repo = KeywordRepository()
        site = await site_repo.create_site(
            session, tenant_id=tenant_id, name="Band Site", domain="band.example"
        )
        kw, _ = await kw_repo.upsert_keyword(
            session, tenant_id=tenant_id, site_id=site.id, keyword_text=f"kw-{position}"
        )
        session.add(
            KeywordMetric(
                tenant_id=tenant_id,
                site_id=site.id,
                keyword_id=kw.id,
                page_id=None,
                metric_date=date(2026, 11, 20),
                period_start=date(2026, 11, 1),
                period_end=date(2026, 11, 28),
                clicks=10,
                impressions=100,
                ctr=10.0,
                avg_position=position,
                source="gsc",
            )
        )
        await session.commit()
        site_id = site.id
        kw_id = kw.id

    headers = {"X-Tenant-Id": tenant_id}
    base = f"/api/v1/sites/{site_id}/keywords"
    for band in ("1-3", "4-10", "11-20", "20+"):
        res = await api_client.get(base, params={"position_band": band}, headers=headers)
        assert res.status_code == 200
        ids_in_band = [item["id"] for item in res.json()["items"]]
        if band == expected_band:
            assert ids_in_band == [kw_id]
        else:
            assert ids_in_band == []
