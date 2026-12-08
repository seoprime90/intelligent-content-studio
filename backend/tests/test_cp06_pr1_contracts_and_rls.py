"""CP06-PR1 tests: Alembic 0013 cycle, TenantSettings ORM/FORCE RLS, and frozen contracts."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from icpe.config import Settings, derive_sync_database_url, get_settings
from icpe.db import Base, TenantSettings
from icpe.schemas.reports import (
    CSV_FORMULA_PREFIXES,
    AiCostByCapabilityItem,
    AiCostByProviderItem,
    AiCostsReportRead,
    OverviewActivityItem,
    OverviewKpis,
    OverviewRecentProject,
    OverviewReportRead,
    OverviewServiceHealth,
    OverviewStageCount,
    ProductionReportRead,
    ProductionThroughputPoint,
    ReportExportType,
    SearchDailyPoint,
    SearchReportRead,
    SearchTopPageItem,
    SearchTopQueryItem,
    SearchTotals,
    WpDeliverySummary,
)
from icpe.schemas.tenant_settings import TenantSettingsRead, TenantSettingsUpdateRequest

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return cfg


def _derived_test_db_urls(base_async_url: str, suffix: str) -> tuple[str, str, str, str]:
    parsed = make_url(base_async_url)
    base_db = parsed.database or "icpe_test"
    isolated_db = f"{base_db}_{suffix}_test"
    admin_sync_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    mig_async_url = parsed.set(database=isolated_db).render_as_string(hide_password=False)
    mig_sync_url = derive_sync_database_url(mig_async_url)
    return isolated_db, admin_sync_url, mig_async_url, mig_sync_url


def _run_alembic(mig_async_url: str, mig_sync_url: str, action: str, revision: str) -> None:
    prev_db_url = os.environ.get("DATABASE_URL")
    prev_sync_url = os.environ.get("DATABASE_URL_SYNC")
    try:
        os.environ["DATABASE_URL"] = mig_async_url
        os.environ["DATABASE_URL_SYNC"] = mig_sync_url
        get_settings.cache_clear()
        if action == "upgrade":
            command.upgrade(_alembic_config(), revision)
        else:
            command.downgrade(_alembic_config(), revision)
    finally:
        if prev_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db_url
        if prev_sync_url is None:
            os.environ.pop("DATABASE_URL_SYNC", None)
        else:
            os.environ["DATABASE_URL_SYNC"] = prev_sync_url
        get_settings.cache_clear()


@asynccontextmanager
async def _isolated_cp06_db(
    base_async_url: str,
    suffix: str,
) -> AsyncIterator[tuple[str, str, str]]:
    isolated_db, admin_sync_url, mig_async_url, mig_sync_url = _derived_test_db_urls(
        base_async_url, suffix
    )

    def _create_and_migrate() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {isolated_db}")
            conn.execute(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                        CREATE ROLE icpe_app_runtime LOGIN PASSWORD 'runtime_test_pw' NOBYPASSRLS;
                    END IF;
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                        CREATE ROLE icpe_mcp_readonly LOGIN PASSWORD 'mcp_test_pw' NOBYPASSRLS;
                    END IF;
                END $$;
                """
            )

        _run_alembic(mig_async_url, mig_sync_url, "upgrade", "head")

    def _drop_db() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")

    await asyncio.to_thread(_create_and_migrate)
    try:
        yield isolated_db, mig_async_url, mig_sync_url
    finally:
        await asyncio.to_thread(_drop_db)


def test_tenant_settings_orm_metadata_and_constraints() -> None:
    assert "tenant_settings" in Base.metadata.tables
    table = TenantSettings.__table__
    constraint_names = {c.name for c in table.constraints if c.name is not None}
    assert "uq_tenant_settings_tenant_id" in constraint_names
    assert "fk_tenant_settings_tenant_id" in constraint_names
    assert "fk_tenant_settings_default_site_tenant" in constraint_names
    assert "ck_tenant_settings_default_locale" in constraint_names

    site_fk = next(
        fk
        for fk in table.foreign_keys
        if fk.constraint.name == "fk_tenant_settings_default_site_tenant"
    )
    assert site_fk.constraint.ondelete == "SET NULL (default_site_id)"


def test_tenant_settings_contracts_frozen_and_virtual_defaults() -> None:
    settings = Settings(
        _env_file=None,
        media_tenant_quota_bytes=2_147_483_648,
        media_tenant_quota_count=750,
    )
    virtual = TenantSettingsRead.virtual_defaults(tenant_id="ten_123", settings=settings)
    assert virtual.tenant_id == "ten_123"
    assert virtual.workspace_display_name is None
    assert virtual.default_locale == "fa-IR"
    assert virtual.default_tone == "professional"
    assert virtual.default_site_id is None
    assert virtual.media_quota_bytes == 2_147_483_648
    assert virtual.media_quota_count == 750
    assert virtual.updated_at is None

    with pytest.raises(ValidationError):
        virtual.default_tone = "casual"  # type: ignore[misc]

    with pytest.raises(ValidationError):
        TenantSettingsUpdateRequest()

    with pytest.raises(ValidationError):
        TenantSettingsUpdateRequest(extra_field="nope")  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        TenantSettingsUpdateRequest(default_tone="   ")

    clear_name = TenantSettingsUpdateRequest(workspace_display_name="   ")
    assert clear_name.workspace_display_name is None
    assert "workspace_display_name" in clear_name.model_fields_set


def test_reports_contracts_frozen_and_roundtrip() -> None:
    now = datetime(2026, 12, 8, 8, 0, tzinfo=UTC)
    today = date(2026, 12, 8)

    overview = OverviewReportRead(
        tenant_id="ten_1",
        generated_at=now,
        kpis=OverviewKpis(
            total_projects=4,
            projects_by_stage=[OverviewStageCount(stage="approved", count=2)],
            articles_generated=3,
            articles_approved=2,
            wp_drafts_synced=1,
            wp_drafts_attention=0,
            media_assets_active=5,
            media_bytes_used=1024,
            media_quota_bytes=1_073_741_824,
            media_quota_count=500,
        ),
        recent_projects=[
            OverviewRecentProject(
                id="prj_1",
                tenant_id="ten_1",
                site_id="site_1",
                title="راهنمای سئو",
                status="approved",
                updated_at=now,
            )
        ],
        recent_activity=[
            OverviewActivityItem(
                id="evt_1",
                tenant_id="ten_1",
                event_type="wp_draft_synced",
                actor="editor@example.com",
                target="راهنمای سئو",
                created_at=now,
            )
        ],
        service_health=OverviewServiceHealth(
            postgresql="ok",
            redis="ok",
            minio="ok",
            ai_providers_configured=2,
        ),
    )
    with pytest.raises(ValidationError):
        overview.tenant_id = "ten_2"  # type: ignore[misc]
    assert OverviewReportRead.model_validate_json(overview.model_dump_json()) == overview

    production = ProductionReportRead(
        tenant_id="ten_1",
        site_id="site_1",
        date_from=today,
        date_to=today,
        throughput_series=[
            ProductionThroughputPoint(
                date=today, briefs_created=2, articles_generated=1, wp_drafts_synced=1
            )
        ],
        wp_delivery_summary=WpDeliverySummary(synced=1, pending=0, failed=0, requires_attention=0),
    )
    assert "ai_cost_by_capability" not in ProductionReportRead.model_fields
    assert "ai_cost_by_provider" not in ProductionReportRead.model_fields
    assert ProductionReportRead.model_validate_json(production.model_dump_json()) == production

    ai_costs = AiCostsReportRead(
        tenant_id="ten_1",
        date_from=today,
        date_to=today,
        total_requests=2,
        total_tokens=4500,
        total_cost_usd=0.045,
        ai_cost_by_capability=[
            AiCostByCapabilityItem(
                capability="article_generation",
                request_count=2,
                total_tokens=4500,
                total_cost_usd=0.045,
            )
        ],
        ai_cost_by_provider=[
            AiCostByProviderItem(
                provider_name="9router",
                request_count=2,
                total_tokens=4500,
                total_cost_usd=0.045,
                error_rate=0.0,
                fallback_rate=0.0,
            )
        ],
    )
    with pytest.raises(ValidationError):
        ai_costs.total_cost_usd = 1.0  # type: ignore[misc]
    assert AiCostsReportRead.model_validate_json(ai_costs.model_dump_json()) == ai_costs

    export_adapter = TypeAdapter(ReportExportType)
    assert export_adapter.validate_python("production") == "production"
    assert export_adapter.validate_python("search") == "search"
    assert export_adapter.validate_python("ai_cost") == "ai_cost"
    with pytest.raises(ValidationError):
        export_adapter.validate_python("overview")

    assert CSV_FORMULA_PREFIXES == ("=", "+", "-", "@", "\t", "\r", "\n")

    search = SearchReportRead(
        tenant_id="ten_1",
        site_id=None,
        date_from=today,
        date_to=today,
        totals=SearchTotals(clicks=120, impressions=2400, avg_ctr=0.05, avg_position=8.4),
        daily_series=[
            SearchDailyPoint(
                date=today, clicks=120, impressions=2400, avg_ctr=0.05, avg_position=8.4
            )
        ],
        top_pages=[
            SearchTopPageItem(
                page_id="pg_1",
                url="https://example.com/seo",
                title="سئو",
                clicks=80,
                impressions=1400,
                avg_ctr=0.057,
                avg_position=6.2,
            )
        ],
        top_queries=[
            SearchTopQueryItem(
                keyword_id="kw_1",
                query="آموزش سئو",
                clicks=60,
                impressions=1000,
                avg_ctr=0.06,
                avg_position=5.1,
            )
        ],
    )
    assert SearchReportRead.model_validate_json(search.model_dump_json()) == search


@pytest.mark.asyncio
async def test_postgres_0013_migration_cycle_force_rls_and_composite_fk() -> None:
    test_db_url = os.environ.get("ICPE_TEST_DATABASE_URL")
    if not test_db_url:
        pytest.skip("ICPE_TEST_DATABASE_URL is not configured for PostgreSQL 0013 RLS test")

    async with _isolated_cp06_db(test_db_url, "cp06_pr1") as (_db, mig_async_url, mig_sync_url):
        # Verify downgrade to 0012 and upgrade back to head
        await asyncio.to_thread(
            _run_alembic, mig_async_url, mig_sync_url, "downgrade", "0012_cp05_wp_media_objects"
        )
        await asyncio.to_thread(_run_alembic, mig_async_url, mig_sync_url, "upgrade", "head")

        engine = create_async_engine(mig_async_url)
        Session = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with Session() as session:
                rls_row = (
                    await session.execute(
                        text(
                            """
                            SELECT relrowsecurity, relforcerowsecurity
                            FROM pg_class
                            WHERE relnamespace = 'public'::regnamespace
                              AND relname = 'tenant_settings'
                            """
                        )
                    )
                ).one()
                assert rls_row.relrowsecurity is True
                assert rls_row.relforcerowsecurity is True

                policy_count = (
                    await session.execute(
                        text(
                            """
                            SELECT count(*)
                            FROM pg_policies
                            WHERE schemaname = 'public'
                              AND tablename = 'tenant_settings'
                              AND policyname = 'tenant_settings_tenant_isolation'
                            """
                        )
                    )
                ).scalar_one()
                assert policy_count == 1

                # Seed two tenants and sites
                await session.execute(
                    text(
                        """
                        INSERT INTO tenants (id, name, status, created_at, updated_at)
                        VALUES
                            ('ten_a', 'Tenant A', 'active', now(), now()),
                            ('ten_b', 'Tenant B', 'active', now(), now())
                        """
                    )
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO sites (
                            id, tenant_id, name, domain, base_url, cms_type,
                            language, status, created_at, updated_at
                        )
                        VALUES
                            (
                                'site_a', 'ten_a', 'Site A', 'a.example.com',
                                'https://a.example.com', 'wordpress', 'fa', 'active', now(), now()
                            ),
                            (
                                'site_b', 'ten_b', 'Site B', 'b.example.com',
                                'https://b.example.com', 'wordpress', 'fa', 'active', now(), now()
                            )
                        """
                    )
                )
                await session.commit()

            # Cross-tenant default_site_id must fail composite FK
            async with Session() as session:
                await session.execute(
                    text("SELECT set_config('app.current_tenant_id', 'ten_a', true)")
                )
                with pytest.raises(IntegrityError):
                    await session.execute(
                        text(
                            """
                            INSERT INTO tenant_settings (
                                id, tenant_id, default_locale, default_tone,
                                default_site_id, created_at, updated_at
                            ) VALUES (
                                'tset_bad', 'ten_a', 'fa-IR', 'professional',
                                'site_b', now(), now()
                            )
                            """
                        )
                    )
                    await session.commit()
                await session.rollback()

            # Insert valid settings for ten_a and ten_b, then verify RLS under icpe_app_runtime
            async with Session() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO tenant_settings (
                            id, tenant_id, workspace_display_name, default_locale,
                            default_tone, default_site_id, created_at, updated_at
                        ) VALUES
                            (
                                'tset_a', 'ten_a', 'تست الف', 'fa-IR',
                                'professional', 'site_a', now(), now()
                            ),
                            (
                                'tset_b', 'ten_b', 'Test B', 'en-US',
                                'casual', 'site_b', now(), now()
                            );
                        """
                    )
                )
                await session.commit()

            async with Session() as session:
                await session.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                # Unset tenant_id -> 0 rows
                rows_unset = (
                    (await session.execute(text("SELECT id FROM tenant_settings"))).scalars().all()
                )
                assert rows_unset == []

                # Set tenant_id = ten_a -> only tset_a visible
                await session.execute(
                    text("SELECT set_config('app.current_tenant_id', 'ten_a', true)")
                )
                rows_a = (
                    (await session.execute(text("SELECT id FROM tenant_settings"))).scalars().all()
                )
                assert rows_a == ["tset_a"]

                # Cross-tenant insert under RLS fails
                with pytest.raises(DBAPIError):
                    await session.execute(
                        text(
                            """
                            INSERT INTO tenant_settings (
                                id, tenant_id, default_locale, default_tone, created_at, updated_at
                            ) VALUES ('tset_b2', 'ten_b', 'fa-IR', 'professional', now(), now())
                            """
                        )
                    )
                await session.rollback()

            # Deleting site_a must NULL ONLY default_site_id and preserve tenant_id + row
            async with Session() as session:
                await session.execute(text("DELETE FROM sites WHERE id = 'site_a'"))
                await session.commit()

            async with Session() as session:
                row = (
                    await session.execute(
                        text(
                            "SELECT tenant_id, default_site_id "
                            "FROM tenant_settings WHERE id = 'tset_a'"
                        )
                    )
                ).one()
                assert row.tenant_id == "ten_a"
                assert row.default_site_id is None
        finally:
            await engine.dispose()
