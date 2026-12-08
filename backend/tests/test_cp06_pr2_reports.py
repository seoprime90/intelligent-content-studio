"""CP06-PR2 tests: reporting endpoints, split RBAC, bounds, RLS isolation, and CSV safety."""

from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Header
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.ai_models import AIProvider, AIRequestLog, AIUsageRecord
from icpe.db.media_models import MediaAsset
from icpe.db.models import (
    Article,
    ArticleSeoEnrichment,
    ContentBrief,
    ContentPage,
    ContentProject,
    DomainEvent,
    Keyword,
    KeywordMetric,
    Site,
    Tenant,
)
from icpe.db.wp_models import WordPressPostMapping
from icpe.security import TenantContext
from icpe.security.auth import get_authoritative_tenant_context, get_tenant_context
from icpe.services.reports_service import render_csv_attachment, sanitize_csv_cell


def _install_role_headers(api_client: AsyncClient) -> None:
    app = api_client._transport.app  # type: ignore[attr-defined]

    async def _role_ctx(
        x_tenant_id: str = Header(alias="X-Tenant-Id"),
        x_dev_user: str = Header(default="actor", alias="X-Dev-User"),
        x_role: str = Header(default="editor", alias="X-Role"),
    ) -> TenantContext:
        return TenantContext(
            tenant_id=x_tenant_id,
            actor=x_dev_user,
            role=x_role,
            user_id=x_dev_user,
        )

    app.dependency_overrides[get_tenant_context] = _role_ctx
    app.dependency_overrides[get_authoritative_tenant_context] = _role_ctx


def test_sanitize_csv_cell_formula_injection_and_numeric_preservation() -> None:
    assert sanitize_csv_cell("=CMD()") == "'=CMD()"
    assert sanitize_csv_cell("+1+1") == "'+1+1"
    assert sanitize_csv_cell("-1+1") == "'-1+1"
    assert sanitize_csv_cell("@SUM(A1:A2)") == "'@SUM(A1:A2)"

    # Whitespace and control characters before formula triggers
    assert sanitize_csv_cell("   =1+1") == "'   =1+1"
    assert sanitize_csv_cell("\x00=1+1") == "'\x00=1+1"
    assert sanitize_csv_cell(" \x1f@SUM(A1)") == "' \x1f@SUM(A1)"
    assert sanitize_csv_cell("\x0b+HYPERLINK()") == "'\x0b+HYPERLINK()"

    # Leading tab, CR, LF
    assert sanitize_csv_cell("\tfoo") == "'\tfoo"
    assert sanitize_csv_cell("\r=1+1") == "'\r=1+1"
    assert sanitize_csv_cell("\n-1+1") == "'\n-1+1"

    # Typed numeric values (including legitimate negative numbers) stay numeric
    assert sanitize_csv_cell(-42) == -42
    assert isinstance(sanitize_csv_cell(-42), int)
    assert sanitize_csv_cell(-12.5) == -12.5
    assert isinstance(sanitize_csv_cell(-12.5), float)
    assert sanitize_csv_cell(0) == 0
    assert sanitize_csv_cell(3.14) == 3.14

    # Booleans, None, and normal strings
    assert sanitize_csv_cell(True) == "true"
    assert sanitize_csv_cell(False) == "false"
    assert sanitize_csv_cell(None) == ""
    assert sanitize_csv_cell("گزارش سئو") == "گزارش سئو"

    rendered = render_csv_attachment(
        ["label", "delta"],
        [["  =HYPERLINK()", -15.25], ["\tbad", 10]],
    )
    assert rendered.startswith("\ufeff")
    parsed = list(csv.reader(io.StringIO(rendered.lstrip("\ufeff"))))
    assert parsed == [
        ["label", "delta"],
        ["'  =HYPERLINK()", "-15.25"],
        ["'\tbad", "10"],
    ]


@pytest.mark.asyncio
async def test_reports_endpoints_rbac_bounds_isolation_and_export(
    api_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _install_role_headers(api_client)

    suffix = uuid.uuid4().hex[:6]
    t1 = f"ten-rep-1-{suffix}"
    t2 = f"ten-rep-2-{suffix}"
    t_empty = f"ten-rep-empty-{suffix}"

    db_session.add_all(
        [
            Tenant(id=t1, name="Reporting Tenant 1", status="active"),
            Tenant(id=t2, name="Reporting Tenant 2", status="active"),
            Tenant(id=t_empty, name="Empty Tenant", status="active"),
        ]
    )
    await db_session.flush()

    site1 = Site(
        id=f"site-1-{suffix}",
        tenant_id=t1,
        name="Site One",
        domain=f"site1-{suffix}.example.com",
        base_url=f"https://site1-{suffix}.example.com",
    )
    site1_b = Site(
        id=f"site-1b-{suffix}",
        tenant_id=t1,
        name="Site One B",
        domain=f"site1b-{suffix}.example.com",
        base_url=f"https://site1b-{suffix}.example.com",
    )
    site2 = Site(
        id=f"site-2-{suffix}",
        tenant_id=t2,
        name="Site Two",
        domain=f"site2-{suffix}.example.com",
        base_url=f"https://site2-{suffix}.example.com",
    )
    db_session.add_all([site1, site1_b, site2])
    await db_session.flush()

    today = datetime.now(UTC).date()
    now_dt = datetime.combine(today, datetime.min.time(), tzinfo=UTC) + timedelta(hours=10)
    yesterday_dt = now_dt - timedelta(days=1)

    proj1 = ContentProject(
        id=f"prj-1-{suffix}",
        tenant_id=t1,
        site_id=site1.id,
        title="Project Alpha",
        status="approved",
        created_at=yesterday_dt,
        updated_at=now_dt,
    )
    proj1_b = ContentProject(
        id=f"prj-1b-{suffix}",
        tenant_id=t1,
        site_id=site1_b.id,
        title="Project Beta",
        status="draft",
        created_at=now_dt,
        updated_at=yesterday_dt,
    )
    proj2 = ContentProject(
        id=f"prj-2-{suffix}",
        tenant_id=t2,
        site_id=site2.id,
        title="Tenant 2 Secret Project",
        status="approved",
        created_at=now_dt,
        updated_at=now_dt,
    )
    db_session.add_all([proj1, proj1_b, proj2])
    await db_session.flush()

    brief1 = ContentBrief(
        id=f"brf-1-{suffix}",
        tenant_id=t1,
        project_id=proj1.id,
        site_id=site1.id,
        version=1,
        status="approved",
        created_at=yesterday_dt,
        updated_at=yesterday_dt,
    )
    brief1_b = ContentBrief(
        id=f"brf-1b-{suffix}",
        tenant_id=t1,
        project_id=proj1_b.id,
        site_id=site1_b.id,
        version=1,
        status="draft",
        created_at=now_dt,
        updated_at=now_dt,
    )
    brief2 = ContentBrief(
        id=f"brf-2-{suffix}",
        tenant_id=t2,
        project_id=proj2.id,
        site_id=site2.id,
        version=1,
        status="approved",
        created_at=now_dt,
        updated_at=now_dt,
    )
    db_session.add_all([brief1, brief1_b, brief2])
    await db_session.flush()

    art1 = Article(
        id=f"art-1-{suffix}",
        tenant_id=t1,
        project_id=proj1.id,
        site_id=site1.id,
        brief_id=brief1.id,
        version=1,
        status="approved",
        title="Approved Article",
        created_at=now_dt,
        updated_at=now_dt,
    )
    art1_b = Article(
        id=f"art-1b-{suffix}",
        tenant_id=t1,
        project_id=proj1_b.id,
        site_id=site1_b.id,
        brief_id=brief1_b.id,
        version=1,
        status="draft",
        title="Draft Article",
        created_at=now_dt,
        updated_at=now_dt,
    )
    art2 = Article(
        id=f"art-2-{suffix}",
        tenant_id=t2,
        project_id=proj2.id,
        site_id=site2.id,
        brief_id=brief2.id,
        version=1,
        status="approved",
        title="Tenant 2 Article",
        created_at=now_dt,
        updated_at=now_dt,
    )
    db_session.add_all([art1, art1_b, art2])
    await db_session.flush()

    seo1 = ArticleSeoEnrichment(
        id=f"seo-1-{suffix}",
        tenant_id=t1,
        project_id=proj1.id,
        article_id=art1.id,
        site_id=site1.id,
        version=1,
        status="approved",
        seo_title="SEO Title 1",
        slug="seo-title-1",
    )
    seo1_b = ArticleSeoEnrichment(
        id=f"seo-1b-{suffix}",
        tenant_id=t1,
        project_id=proj1_b.id,
        article_id=art1_b.id,
        site_id=site1_b.id,
        version=1,
        status="approved",
        seo_title="SEO Title 1B",
        slug="seo-title-1b",
    )
    seo2 = ArticleSeoEnrichment(
        id=f"seo-2-{suffix}",
        tenant_id=t2,
        project_id=proj2.id,
        article_id=art2.id,
        site_id=site2.id,
        version=1,
        status="approved",
        seo_title="SEO Title 2",
        slug="seo-title-2",
    )
    db_session.add_all([seo1, seo1_b, seo2])
    await db_session.flush()

    wp1 = WordPressPostMapping(
        id=f"wpm-1-{suffix}",
        tenant_id=t1,
        site_id=site1.id,
        project_id=proj1.id,
        article_id=art1.id,
        article_version=1,
        seo_enrichment_id=seo1.id,
        seo_version=1,
        wp_post_id="101",
        sync_status="synced",
        last_synced_at=now_dt,
        created_at=now_dt,
        updated_at=now_dt,
    )
    wp1_b = WordPressPostMapping(
        id=f"wpm-1b-{suffix}",
        tenant_id=t1,
        site_id=site1_b.id,
        project_id=proj1_b.id,
        article_id=art1_b.id,
        article_version=1,
        seo_enrichment_id=seo1_b.id,
        seo_version=1,
        wp_post_id="102",
        sync_status="requires_attention",
        created_at=now_dt,
        updated_at=now_dt,
    )
    wp2 = WordPressPostMapping(
        id=f"wpm-2-{suffix}",
        tenant_id=t2,
        site_id=site2.id,
        project_id=proj2.id,
        article_id=art2.id,
        article_version=1,
        seo_enrichment_id=seo2.id,
        seo_version=1,
        wp_post_id="201",
        sync_status="synced",
        last_synced_at=now_dt,
        created_at=now_dt,
        updated_at=now_dt,
    )
    db_session.add_all([wp1, wp1_b, wp2])

    db_session.add_all(
        [
            MediaAsset(
                id=f"med-1-{suffix}",
                tenant_id=t1,
                site_id=site1.id,
                sha256_original="a" * 64,
                original_filename="hero.png",
                mime_type="image/png",
                byte_size=1500,
                derived_byte_size=500,
                storage_bucket="icpe-media",
                original_object_key=f"tenants/{t1}/assets/med-1/hero.png",
                status="ready",
            ),
            MediaAsset(
                id=f"med-2-{suffix}",
                tenant_id=t2,
                site_id=site2.id,
                sha256_original="b" * 64,
                original_filename="t2.png",
                mime_type="image/png",
                byte_size=9999,
                derived_byte_size=1,
                storage_bucket="icpe-media",
                original_object_key=f"tenants/{t2}/assets/med-2/t2.png",
                status="ready",
            ),
            DomainEvent(
                id=f"evt-1-{suffix}",
                tenant_id=t1,
                site_id=site1.id,
                event_type="content.article.approved",
                aggregate_type="article",
                aggregate_id=art1.id,
                actor="owner-1",
                occurred_at=now_dt,
            ),
            AIProvider(
                id=f"aip-1-{suffix}",
                tenant_id=t1,
                vendor="openai",
                name="Primary OpenAI",
                adapter_type="openai_compatible",
                is_enabled=True,
                encrypted_credentials="enc_secret_should_never_leak",
            ),
            AIUsageRecord(
                id=f"usg-1-{suffix}",
                tenant_id=t1,
                site_id=site1.id,
                task_key="article_gen",
                capability="text_generation",
                provider_id=f"aip-1-{suffix}",
                provider_name="  =EvilProvider()",
                model_key="gpt-4o-mini",
                correlation_id="corr-1",
                input_tokens=1000,
                output_tokens=500,
                measured_cost_usd=0.25,
                status="success",
                recorded_at=now_dt,
            ),
            AIRequestLog(
                id=f"rlog-1-{suffix}",
                tenant_id=t1,
                site_id=site1.id,
                correlation_id="corr-1",
                task_key="article_gen",
                capability="text_generation",
                provider_name="  =EvilProvider()",
                model_key="gpt-4o-mini",
                attempt_number=1,
                is_fallback=True,
                status="error",
                created_at=now_dt,
            ),
            AIUsageRecord(
                id=f"usg-2-{suffix}",
                tenant_id=t2,
                site_id=site2.id,
                task_key="article_gen",
                capability="text_generation",
                provider_name="Tenant2Provider",
                model_key="gpt-4o",
                correlation_id="corr-2",
                input_tokens=5000,
                output_tokens=5000,
                measured_cost_usd=99.0,
                status="success",
                recorded_at=now_dt,
            ),
        ]
    )

    page1 = ContentPage(
        id=f"pg-1-{suffix}",
        tenant_id=t1,
        site_id=site1.id,
        external_id="1001",
        url="https://site1.example.com/seo-guide",
        slug="seo-guide",
        title="\t=FORMULA_PAGE()",
    )
    kw1 = Keyword(
        id=f"kw-1-{suffix}",
        tenant_id=t1,
        site_id=site1.id,
        normalized_keyword="سئو فنی",
        display_keyword="\x1f+INJECT_QUERY",
    )
    page2 = ContentPage(
        id=f"pg-2-{suffix}",
        tenant_id=t2,
        site_id=site2.id,
        external_id="2001",
        url="https://site2.example.com/secret",
        slug="secret",
        title="Tenant 2 Secret Page",
    )
    kw2 = Keyword(
        id=f"kw-2-{suffix}",
        tenant_id=t2,
        site_id=site2.id,
        normalized_keyword="secret kw",
        display_keyword="secret kw",
    )
    db_session.add_all([page1, kw1, page2, kw2])
    await db_session.flush()

    db_session.add_all(
        [
            KeywordMetric(
                id=f"km-1-{suffix}",
                tenant_id=t1,
                site_id=site1.id,
                keyword_id=kw1.id,
                page_id=page1.id,
                metric_date=today,
                period_start=today - timedelta(days=7),
                period_end=today,
                clicks=40,
                impressions=400,
                ctr=0.1,
                avg_position=4.5,
            ),
            KeywordMetric(
                id=f"km-2-{suffix}",
                tenant_id=t2,
                site_id=site2.id,
                keyword_id=kw2.id,
                page_id=page2.id,
                metric_date=today,
                period_start=today - timedelta(days=7),
                period_end=today,
                clicks=900,
                impressions=9000,
                ctr=0.1,
                avg_position=1.2,
            ),
        ]
    )
    await db_session.commit()

    h_owner1 = {"X-Tenant-Id": t1, "X-Dev-User": "owner-1", "X-Role": "owner"}
    h_admin1 = {"X-Tenant-Id": t1, "X-Dev-User": "admin-1", "X-Role": "admin"}
    h_editor1 = {"X-Tenant-Id": t1, "X-Dev-User": "editor-1", "X-Role": "editor"}
    h_viewer1 = {"X-Tenant-Id": t1, "X-Dev-User": "viewer-1", "X-Role": "viewer"}
    h_owner2 = {"X-Tenant-Id": t2, "X-Dev-User": "owner-2", "X-Role": "owner"}
    h_empty = {"X-Tenant-Id": t_empty, "X-Dev-User": "owner-empty", "X-Role": "owner"}

    # 1. Overview (ALL_ROLES) + no secret leakage
    ov_resp = await api_client.get("/api/v1/reports/overview", headers=h_viewer1)
    assert ov_resp.status_code == 200
    ov = ov_resp.json()
    assert ov["tenant_id"] == t1
    assert ov["kpis"]["total_projects"] == 2
    assert ov["kpis"]["articles_generated"] == 2
    assert ov["kpis"]["articles_approved"] == 1
    assert ov["kpis"]["wp_drafts_synced"] == 1
    assert ov["kpis"]["wp_drafts_attention"] == 1
    assert ov["kpis"]["media_assets_active"] == 1
    assert ov["kpis"]["media_bytes_used"] == 2000
    assert ov["service_health"]["postgresql"] == "ok"
    assert ov["service_health"]["ai_providers_configured"] == 1
    assert "enc_secret_should_never_leak" not in ov_resp.text
    assert len(ov["recent_projects"]) == 2
    assert len(ov["recent_activity"]) == 1

    # 2. Production (ALL_ROLES, site_id filter, no AI cost data)
    prod_resp = await api_client.get(
        f"/api/v1/reports/production?site_id={site1.id}",
        headers=h_editor1,
    )
    assert prod_resp.status_code == 200
    prod = prod_resp.json()
    assert prod["site_id"] == site1.id
    assert prod["wp_delivery_summary"] == {
        "synced": 1,
        "pending": 0,
        "failed": 0,
        "requires_attention": 1 - 1,  # site1 only has synced=1
    }
    assert "total_cost_usd" not in prod_resp.text

    # 3. Search (ALL_ROLES, limit bounds)
    search_resp = await api_client.get("/api/v1/reports/search?limit=10", headers=h_viewer1)
    assert search_resp.status_code == 200
    search_data = search_resp.json()
    assert search_data["totals"]["clicks"] == 40
    assert search_data["totals"]["impressions"] == 400
    assert len(search_data["top_pages"]) == 1
    assert len(search_data["top_queries"]) == 1

    # Date range & limit bounds -> 422
    bad_range = await api_client.get(
        "/api/v1/reports/production?date_from=2026-12-10&date_to=2026-12-01",
        headers=h_editor1,
    )
    assert bad_range.status_code == 422

    too_wide = await api_client.get(
        f"/api/v1/reports/search?date_from={(today - timedelta(days=366)).isoformat()}"
        f"&date_to={today.isoformat()}",
        headers=h_viewer1,
    )
    assert too_wide.status_code == 422

    bad_limit = await api_client.get("/api/v1/reports/search?limit=101", headers=h_viewer1)
    assert bad_limit.status_code == 422

    # 4. Split RBAC on /ai-costs and /export?report_type=ai_cost
    assert (await api_client.get("/api/v1/reports/ai-costs", headers=h_editor1)).status_code == 403
    assert (await api_client.get("/api/v1/reports/ai-costs", headers=h_viewer1)).status_code == 403
    assert (
        await api_client.get(
            "/api/v1/reports/export?report_type=ai_cost&format=csv",
            headers=h_editor1,
        )
    ).status_code == 403
    assert (
        await api_client.get(
            "/api/v1/reports/export?report_type=ai_cost&format=json",
            headers=h_viewer1,
        )
    ).status_code == 403

    ai_resp = await api_client.get("/api/v1/reports/ai-costs", headers=h_admin1)
    assert ai_resp.status_code == 200
    ai_data = ai_resp.json()
    assert ai_data["total_requests"] == 1
    assert ai_data["total_tokens"] == 1500
    assert ai_data["total_cost_usd"] == pytest.approx(0.25)
    assert ai_data["ai_cost_by_provider"][0]["error_rate"] == pytest.approx(1.0)
    assert ai_data["ai_cost_by_provider"][0]["fallback_rate"] == pytest.approx(1.0)

    # 5. Export CSV (UTF-8 BOM + formula injection neutralization) & JSON
    search_csv = await api_client.get(
        "/api/v1/reports/export?report_type=search&format=csv",
        headers=h_viewer1,
    )
    assert search_csv.status_code == 200
    assert "attachment;" in search_csv.headers["content-disposition"]
    assert search_csv.content.startswith(b"\xef\xbb\xbf")
    csv_text = search_csv.content.decode("utf-8-sig")
    assert "'\t=FORMULA_PAGE()" in csv_text
    assert "'\x1f+INJECT_QUERY" in csv_text

    ai_csv = await api_client.get(
        "/api/v1/reports/export?report_type=ai_cost&format=csv",
        headers=h_owner1,
    )
    assert ai_csv.status_code == 200
    assert "'  =EvilProvider()" in ai_csv.content.decode("utf-8-sig")

    prod_json = await api_client.get(
        "/api/v1/reports/export?report_type=production&format=json",
        headers=h_editor1,
    )
    assert prod_json.status_code == 200
    assert "attachment;" in prod_json.headers["content-disposition"]
    assert json.loads(prod_json.text)["tenant_id"] == t1

    # 6. Cross-tenant isolation (Tenant 2 never sees Tenant 1 data)
    t2_ov = (await api_client.get("/api/v1/reports/overview", headers=h_owner2)).json()
    assert t2_ov["kpis"]["total_projects"] == 1
    assert t2_ov["kpis"]["media_bytes_used"] == 10000
    t2_ai = (await api_client.get("/api/v1/reports/ai-costs", headers=h_owner2)).json()
    assert t2_ai["total_cost_usd"] == pytest.approx(99.0)
    assert all(p["provider_name"] != "  =EvilProvider()" for p in t2_ai["ai_cost_by_provider"])

    # 7. Empty tenant case
    for path in (
        "/api/v1/reports/overview",
        "/api/v1/reports/production",
        "/api/v1/reports/search",
        "/api/v1/reports/ai-costs",
        "/api/v1/reports/export?report_type=production&format=csv",
        "/api/v1/reports/export?report_type=search&format=json",
        "/api/v1/reports/export?report_type=ai_cost&format=csv",
    ):
        empty_resp = await api_client.get(path, headers=h_empty)
        assert empty_resp.status_code == 200, f"{path} failed for empty tenant: {empty_resp.text}"


@pytest.mark.asyncio
async def test_search_report_impression_weighted_avg_position_and_zero_impressions(
    api_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _install_role_headers(api_client)

    suffix = uuid.uuid4().hex[:6]
    tenant_id = f"ten-wavg-{suffix}"
    zero_tenant_id = f"ten-wavg-zero-{suffix}"
    db_session.add_all(
        [
            Tenant(id=tenant_id, name="Weighted Avg Tenant", status="active"),
            Tenant(id=zero_tenant_id, name="Zero Impressions Tenant", status="active"),
        ]
    )
    await db_session.flush()

    site = Site(
        id=f"site-wavg-{suffix}",
        tenant_id=tenant_id,
        name="Weighted Avg Site",
        domain=f"wavg-{suffix}.example.com",
        base_url=f"https://wavg-{suffix}.example.com",
    )
    zero_site = Site(
        id=f"site-wavg-zero-{suffix}",
        tenant_id=zero_tenant_id,
        name="Zero Site",
        domain=f"wavg-zero-{suffix}.example.com",
        base_url=f"https://wavg-zero-{suffix}.example.com",
    )
    db_session.add_all([site, zero_site])
    await db_session.flush()

    page_main = ContentPage(
        id=f"pg-wavg-1-{suffix}",
        tenant_id=tenant_id,
        site_id=site.id,
        external_id="3001",
        url="https://wavg.example.com/main",
        slug="main",
        title="Main Page",
    )
    page_other = ContentPage(
        id=f"pg-wavg-2-{suffix}",
        tenant_id=tenant_id,
        site_id=site.id,
        external_id="3002",
        url="https://wavg.example.com/other",
        slug="other",
        title="Other Page",
    )
    page_zero = ContentPage(
        id=f"pg-wavg-z-{suffix}",
        tenant_id=tenant_id,
        site_id=site.id,
        external_id="3003",
        url="https://wavg.example.com/zero",
        slug="zero",
        title="Zero Page",
    )
    page_only_zero = ContentPage(
        id=f"pg-only-z-{suffix}",
        tenant_id=zero_tenant_id,
        site_id=zero_site.id,
        external_id="4001",
        url="https://wavg-zero.example.com/only-zero",
        slug="only-zero",
        title="Only Zero Page",
    )

    kw_main = Keyword(
        id=f"kw-wavg-1-{suffix}",
        tenant_id=tenant_id,
        site_id=site.id,
        normalized_keyword="primary keyword",
        display_keyword="primary keyword",
    )
    kw_secondary = Keyword(
        id=f"kw-wavg-2-{suffix}",
        tenant_id=tenant_id,
        site_id=site.id,
        normalized_keyword="secondary keyword",
        display_keyword="secondary keyword",
    )
    kw_zero = Keyword(
        id=f"kw-wavg-z-{suffix}",
        tenant_id=tenant_id,
        site_id=site.id,
        normalized_keyword="zero keyword",
        display_keyword="zero keyword",
    )
    kw_only_zero = Keyword(
        id=f"kw-only-z-{suffix}",
        tenant_id=zero_tenant_id,
        site_id=zero_site.id,
        normalized_keyword="only zero keyword",
        display_keyword="only zero keyword",
    )
    db_session.add_all(
        [
            page_main,
            page_other,
            page_zero,
            page_only_zero,
            kw_main,
            kw_secondary,
            kw_zero,
            kw_only_zero,
        ]
    )
    await db_session.flush()

    today = datetime.now(UTC).date()
    day_a = today - timedelta(days=2)
    day_b = today - timedelta(days=1)
    day_zero = today

    db_session.add_all(
        [
            # Day A: 1000 imp @ pos 2.0 + 10 imp @ pos 20.0 -> weighted = 2200/1010 != 11.0
            # Also both rows share page_main, so top_pages[page_main] = 2200/1010
            KeywordMetric(
                id=f"km-wavg-1-{suffix}",
                tenant_id=tenant_id,
                site_id=site.id,
                keyword_id=kw_main.id,
                page_id=page_main.id,
                metric_date=day_a,
                period_start=day_a,
                period_end=day_a,
                clicks=100,
                impressions=1000,
                ctr=0.1,
                avg_position=2.0,
            ),
            KeywordMetric(
                id=f"km-wavg-2-{suffix}",
                tenant_id=tenant_id,
                site_id=site.id,
                keyword_id=kw_secondary.id,
                page_id=page_main.id,
                metric_date=day_a,
                period_start=day_a,
                period_end=day_a,
                clicks=1,
                impressions=10,
                ctr=0.1,
                avg_position=20.0,
            ),
            # Day B: kw_main gets 10 imp @ pos 20.0 -> top_queries[kw_main] = 2200/1010 != 11.0
            KeywordMetric(
                id=f"km-wavg-3-{suffix}",
                tenant_id=tenant_id,
                site_id=site.id,
                keyword_id=kw_main.id,
                page_id=page_other.id,
                metric_date=day_b,
                period_start=day_b,
                period_end=day_b,
                clicks=2,
                impressions=10,
                ctr=0.2,
                avg_position=20.0,
            ),
            # Day Zero: 0 impressions -> daily, page, query avg_position & avg_ctr must be 0.0
            KeywordMetric(
                id=f"km-wavg-z-{suffix}",
                tenant_id=tenant_id,
                site_id=site.id,
                keyword_id=kw_zero.id,
                page_id=page_zero.id,
                metric_date=day_zero,
                period_start=day_zero,
                period_end=day_zero,
                clicks=0,
                impressions=0,
                ctr=0.0,
                avg_position=15.0,
            ),
            # Separate tenant with only zero-impression row -> overall totals must be 0.0
            KeywordMetric(
                id=f"km-only-z-{suffix}",
                tenant_id=zero_tenant_id,
                site_id=zero_site.id,
                keyword_id=kw_only_zero.id,
                page_id=page_only_zero.id,
                metric_date=today,
                period_start=today,
                period_end=today,
                clicks=0,
                impressions=0,
                ctr=0.0,
                avg_position=12.5,
            ),
        ]
    )
    await db_session.commit()

    headers = {"X-Tenant-Id": tenant_id, "X-Dev-User": "viewer-wavg", "X-Role": "viewer"}
    resp = await api_client.get(
        f"/api/v1/reports/search?date_from={day_a.isoformat()}&date_to={day_zero.isoformat()}",
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()

    # 1. Overall totals: (2.0*1000 + 20.0*10 + 20.0*10 + 15.0*0) / 1020 = 2400 / 1020
    assert data["totals"]["clicks"] == 103
    assert data["totals"]["impressions"] == 1020
    assert data["totals"]["avg_ctr"] == pytest.approx(103 / 1020)
    assert data["totals"]["avg_position"] == pytest.approx(2400 / 1020)
    assert data["totals"]["avg_position"] != pytest.approx((2.0 + 20.0 + 20.0 + 15.0) / 4)

    # 2. Daily series: day_a weighted = 2200/1010 (not 11.0), day_zero = 0.0
    daily_by_date = {item["date"]: item for item in data["daily_series"]}
    assert daily_by_date[day_a.isoformat()]["avg_ctr"] == pytest.approx(101 / 1010)
    assert daily_by_date[day_a.isoformat()]["avg_position"] == pytest.approx(2200 / 1010)
    assert daily_by_date[day_a.isoformat()]["avg_position"] != pytest.approx(11.0)
    assert daily_by_date[day_b.isoformat()]["avg_ctr"] == pytest.approx(2 / 10)
    assert daily_by_date[day_b.isoformat()]["avg_position"] == pytest.approx(20.0)
    assert daily_by_date[day_zero.isoformat()]["impressions"] == 0
    assert daily_by_date[day_zero.isoformat()]["avg_ctr"] == 0.0
    assert daily_by_date[day_zero.isoformat()]["avg_position"] == 0.0

    # 3. Top pages: page_main weighted = 2200/1010 (not 11.0), page_zero = 0.0
    pages_by_id = {item["page_id"]: item for item in data["top_pages"]}
    assert pages_by_id[page_main.id]["avg_ctr"] == pytest.approx(101 / 1010)
    assert pages_by_id[page_main.id]["avg_position"] == pytest.approx(2200 / 1010)
    assert pages_by_id[page_main.id]["avg_position"] != pytest.approx(11.0)
    assert pages_by_id[page_zero.id]["impressions"] == 0
    assert pages_by_id[page_zero.id]["avg_ctr"] == 0.0
    assert pages_by_id[page_zero.id]["avg_position"] == 0.0

    # 4. Top queries: kw_main weighted = 2200/1010 (not 11.0), kw_zero = 0.0
    queries_by_id = {item["keyword_id"]: item for item in data["top_queries"]}
    assert queries_by_id[kw_main.id]["avg_ctr"] == pytest.approx(102 / 1010)
    assert queries_by_id[kw_main.id]["avg_position"] == pytest.approx(2200 / 1010)
    assert queries_by_id[kw_main.id]["avg_position"] != pytest.approx(11.0)
    assert queries_by_id[kw_zero.id]["impressions"] == 0
    assert queries_by_id[kw_zero.id]["avg_ctr"] == 0.0
    assert queries_by_id[kw_zero.id]["avg_position"] == 0.0

    # 5. Zero-impressions-only tenant overall totals
    zero_headers = {
        "X-Tenant-Id": zero_tenant_id,
        "X-Dev-User": "viewer-zero",
        "X-Role": "viewer",
    }
    zero_resp = await api_client.get(
        f"/api/v1/reports/search?date_from={today.isoformat()}&date_to={today.isoformat()}",
        headers=zero_headers,
    )
    assert zero_resp.status_code == 200, zero_resp.text
    zero_data = zero_resp.json()
    assert zero_data["totals"]["clicks"] == 0
    assert zero_data["totals"]["impressions"] == 0
    assert zero_data["totals"]["avg_ctr"] == 0.0
    assert zero_data["totals"]["avg_position"] == 0.0
