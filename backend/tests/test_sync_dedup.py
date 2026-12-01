"""Synchronization, idempotency, deduplication, and historical metric preservation tests."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.integrations.interfaces import ConnectionCheckResult, GscPerformanceRow
from icpe.repositories import (
    ContentPageRepository,
    DiscoveredPageInput,
    IntelligenceRepository,
    KeywordRepository,
    SiteRepository,
)
from icpe.security import CredentialVault
from icpe.services import SyncService


class FakeCmsAdapter:
    async def test_connection(self) -> ConnectionCheckResult:
        return ConnectionCheckResult(ok=True, provider="wordpress", message="ok", details={})

    async def fetch_content(self, *, include_drafts: bool = False) -> list[DiscoveredPageInput]:
        return [
            DiscoveredPageInput(
                external_id="10",
                content_type="post",
                wp_status="publish",
                url="https://shop.example/kafsh/",
                canonical_url="https://shop.example/kafsh/",
                slug="/kafsh",
                title="راهنمای کفش کوهنوردی",
                meta_description="توضیحات سئو",
                excerpt="خلاصه",
                categories=["کفش"],
                tags=[],
                published_at=datetime(2026, 10, 1, tzinfo=UTC),
                modified_at=datetime(2026, 11, 1, tzinfo=UTC),
                focus_keyword="کفش کوهنوردی",
                rank_math_meta={"rank_math_focus_keyword": "کفش کوهنوردی"},
                rankmath_source="rest_meta",
            )
        ]


class FakeGscAdapter:
    def __init__(self, rows: list[GscPerformanceRow]) -> None:
        self._rows = rows

    async def test_connection(self, property_uri: str) -> ConnectionCheckResult:
        return ConnectionCheckResult(ok=True, provider="gsc", message="ok", details={})

    async def fetch_performance(
        self, property_uri: str, start_date: date, end_date: date
    ) -> list[GscPerformanceRow]:
        return self._rows


@pytest.mark.asyncio
async def test_sync_deduplication_and_history_preservation(db_session: AsyncSession) -> None:
    vault = CredentialVault()
    site_repo = SiteRepository(vault)
    content_repo = ContentPageRepository()
    kw_repo = KeywordRepository()
    intel_repo = IntelligenceRepository()
    sync_svc = SyncService(
        site_repo=site_repo,
        content_repo=content_repo,
        keyword_repo=kw_repo,
        intel_repo=intel_repo,
    )

    site = await site_repo.create_site(
        db_session, tenant_id="tenant-sync", name="Sync Shop", domain="shop.example"
    )
    await site_repo.upsert_integration(
        db_session,
        tenant_id="tenant-sync",
        site_id=site.id,
        provider="gsc",
        status="connected",
        config_json={"property_uri": "https://shop.example/"},
    )

    p1_rows = [
        GscPerformanceRow(
            query="کفش کوهنوردی",
            page_url="https://shop.example/kafsh",
            metric_date=date(2026, 11, 10),
            clicks=15,
            impressions=300,
            ctr_percent=5.0,
            position=7.2,
        ),
        # Arabic ي/ك variant of same normalized keyword must deduplicate!
        GscPerformanceRow(
            query="كفش كوهنوردي",
            page_url="https://shop.example/kafsh/",
            metric_date=date(2026, 11, 11),
            clicks=10,
            impressions=200,
            ctr_percent=5.0,
            position=6.8,
        ),
    ]

    # Run sync twice with same period (must deduplicate pages, keywords, and metrics)
    await sync_svc.run_sync(
        db_session,
        tenant_id="tenant-sync",
        site_id=site.id,
        period_start=date(2026, 11, 1),
        period_end=date(2026, 11, 15),
        cms_adapter=FakeCmsAdapter(),
        gsc_adapter=FakeGscAdapter(p1_rows),
    )
    await sync_svc.run_sync(
        db_session,
        tenant_id="tenant-sync",
        site_id=site.id,
        period_start=date(2026, 11, 1),
        period_end=date(2026, 11, 15),
        cms_adapter=FakeCmsAdapter(),
        gsc_adapter=FakeGscAdapter(p1_rows),
    )

    # Run a third sync for a later period (must preserve prior period rows!)
    p2_rows = [
        GscPerformanceRow(
            query="کفش کوهنوردی",
            page_url="https://shop.example/kafsh/",
            metric_date=date(2026, 11, 20),
            clicks=25,
            impressions=450,
            ctr_percent=5.56,
            position=5.1,
        )
    ]
    await sync_svc.run_sync(
        db_session,
        tenant_id="tenant-sync",
        site_id=site.id,
        period_start=date(2026, 11, 16),
        period_end=date(2026, 11, 25),
        cms_adapter=FakeCmsAdapter(),
        gsc_adapter=FakeGscAdapter(p2_rows),
    )
    await db_session.commit()

    pages = await content_repo.list_pages(db_session, tenant_id="tenant-sync", site_id=site.id)
    assert len(pages) == 1

    kws = await kw_repo.list_keywords(db_session, tenant_id="tenant-sync", site_id=site.id)
    assert len(kws) == 1
    assert kws[0].search_volume_value is None  # GSC never fabricates search volume

    metrics = await kw_repo.list_metrics(db_session, tenant_id="tenant-sync", site_id=site.id)
    assert len(metrics) == 3  # 2 dates from period 1 + 1 date from period 2

    jobs = await intel_repo.list_sync_jobs(db_session, tenant_id="tenant-sync", site_id=site.id)
    assert len(jobs) == 3
    events = await intel_repo.list_events(db_session, tenant_id="tenant-sync", site_id=site.id)
    assert any(e.event_type == "site.sync.completed" for e in events)
