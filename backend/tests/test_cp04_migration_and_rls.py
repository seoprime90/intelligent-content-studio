"""PostgreSQL Alembic 0009 migration, composite FK, FORCE RLS, and role grant tests."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from icpe.config import derive_sync_database_url, get_settings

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


@asynccontextmanager
async def _isolated_cp04_db(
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

        prev_db_url = os.environ.get("DATABASE_URL")
        prev_sync_url = os.environ.get("DATABASE_URL_SYNC")
        try:
            os.environ["DATABASE_URL"] = mig_async_url
            os.environ["DATABASE_URL_SYNC"] = mig_sync_url
            get_settings.cache_clear()
            command.upgrade(_alembic_config(), "head")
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

    def _drop_db() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")

    await asyncio.to_thread(_create_and_migrate)
    try:
        yield isolated_db, mig_async_url, mig_sync_url
    finally:
        await asyncio.to_thread(_drop_db)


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


async def _seed_tenant_chain(session: AsyncSession, suffix: str) -> dict[str, str]:
    tenant_id = f"tenant_{suffix}"
    site_id = f"site_{suffix}"
    project_id = f"proj_{suffix}"
    brief_id = f"brief_{suffix}"
    article_id = f"art_{suffix}"
    seo_id = f"seo_{suffix}"
    job_id = f"wpj_{suffix}"

    await session.execute(
        text(
            "INSERT INTO tenants (id, name, status, created_at, updated_at) "
            "VALUES (:id, :name, 'active', now(), now())"
        ),
        {"id": tenant_id, "name": f"Tenant {suffix}"},
    )
    await session.execute(
        text(
            "INSERT INTO sites ("
            "id, tenant_id, name, domain, base_url, cms_type, language, status, "
            "created_at, updated_at"
            ") VALUES (:id, :tid, :name, :dom, :url, 'wordpress', 'fa', 'active', now(), now())"
        ),
        {
            "id": site_id,
            "tid": tenant_id,
            "name": f"Site {suffix}",
            "dom": f"{suffix}.example.com",
            "url": f"https://{suffix}.example.com",
        },
    )
    await session.execute(
        text(
            "INSERT INTO content_projects ("
            "id, tenant_id, site_id, title, language, status, created_at, updated_at"
            ") VALUES (:id, :tid, :sid, 'Title', 'fa', 'draft', now(), now())"
        ),
        {"id": project_id, "tid": tenant_id, "sid": site_id},
    )
    await session.execute(
        text(
            "INSERT INTO content_briefs ("
            "id, tenant_id, project_id, site_id, version, status, eligible_for_production, "
            "brief_json, cost_basis, created_at, updated_at"
            ") VALUES ("
            ":id, :tid, :pid, :sid, 1, 'approved', true, '{}'::jsonb, 'unknown', now(), now()"
            ")"
        ),
        {"id": brief_id, "tid": tenant_id, "pid": project_id, "sid": site_id},
    )
    await session.execute(
        text(
            "INSERT INTO articles ("
            "id, tenant_id, project_id, site_id, brief_id, version, status, ready_for_handoff, "
            "title, language, blocks_json, serialized_html, word_count, cost_basis, "
            "created_at, updated_at"
            ") VALUES ("
            ":id, :tid, :pid, :sid, :bid, 1, 'approved', true, "
            "'Art', 'fa', '[]'::jsonb, '<p>Body</p>', 10, 'unknown', now(), now()"
            ")"
        ),
        {
            "id": article_id,
            "tid": tenant_id,
            "pid": project_id,
            "sid": site_id,
            "bid": brief_id,
        },
    )
    await session.execute(
        text(
            "INSERT INTO article_seo_enrichments ("
            "id, tenant_id, project_id, site_id, article_id, version, status, ready_for_handoff, "
            "seo_title, meta_description, slug, robots_json, focus_keyword, "
            "secondary_keywords_json, internal_links_json, external_links_json, "
            "schema_json, rank_math_payload_json, seo_score, validation_results_json, "
            "validation_passed, cost_basis, created_at, updated_at"
            ") VALUES ("
            ":id, :tid, :pid, :sid, :aid, 1, 'approved', true, "
            "'SEO Title', 'Desc', :slug, '{}'::jsonb, 'kw', '[]'::jsonb, "
            "'[]'::jsonb, '[]'::jsonb, '{}'::jsonb, '{}'::jsonb, "
            "90, '[]'::jsonb, true, 'unknown', now(), now())"
        ),
        {
            "id": seo_id,
            "tid": tenant_id,
            "pid": project_id,
            "sid": site_id,
            "aid": article_id,
            "slug": f"slug-{suffix}",
        },
    )
    await session.execute(
        text(
            "INSERT INTO wordpress_sync_jobs ("
            "id, tenant_id, site_id, project_id, article_id, article_version, "
            "seo_enrichment_id, seo_version, idempotency_key, job_type, requested_status, status, "
            "fencing_token, attempt_count, max_attempts, created_at, updated_at"
            ") VALUES ("
            ":id, :tid, :sid, :pid, :aid, 1, :seoid, 1, :ikey, 'create_draft', 'draft', 'queued', "
            "0, 0, 4, now(), now())"
        ),
        {
            "id": job_id,
            "tid": tenant_id,
            "sid": site_id,
            "pid": project_id,
            "aid": article_id,
            "seoid": seo_id,
            "ikey": f"ikey_{suffix}",
        },
    )
    return {
        "tenant_id": tenant_id,
        "site_id": site_id,
        "project_id": project_id,
        "article_id": article_id,
        "seo_id": seo_id,
        "job_id": job_id,
    }


@pytest.mark.asyncio
async def test_alembic_0009_cycle_and_constraints(test_db_url: str) -> None:
    async with _isolated_cp04_db(test_db_url, "cp04_mig") as (_, mig_async, mig_sync):
        engine = create_async_engine(mig_async, future=True)
        try:
            async with engine.connect() as conn:
                rows = (
                    (
                        await conn.execute(
                            text(
                                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                                "AND tablename LIKE 'wordpress_%' ORDER BY tablename"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert {
                    "wordpress_post_mappings",
                    "wordpress_site_capabilities",
                    "wordpress_sync_dispatch",
                    "wordpress_sync_events",
                    "wordpress_sync_jobs",
                }.issubset(set(rows))

            # Downgrade to 0008 and verify all 5 tables are removed
            await asyncio.to_thread(
                _run_alembic, mig_async, mig_sync, "downgrade", "0008_cp03_seo_enrichments"
            )
            async with engine.connect() as conn:
                rows_after_down = (
                    (
                        await conn.execute(
                            text(
                                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                                "AND tablename LIKE 'wordpress_%'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert rows_after_down == []

            # Re-upgrade to head
            await asyncio.to_thread(_run_alembic, mig_async, mig_sync, "upgrade", "head")

            # Test composite FK rejection on wordpress_sync_dispatch & draft-only constraint
            factory = async_sessionmaker(bind=engine, expire_on_commit=False)
            async with factory() as session:
                ids_a = await _seed_tenant_chain(session, "a")
                ids_b = await _seed_tenant_chain(session, "b")
                await session.commit()

                # Cross-tenant dispatch row (job_a + tenant_b) must fail composite FK
                with pytest.raises(IntegrityError):
                    await session.execute(
                        text(
                            "INSERT INTO wordpress_sync_dispatch ("
                            "job_id, tenant_id, status, available_at"
                            ") VALUES (:jid, :tid, 'queued', now())"
                        ),
                        {"jid": ids_a["job_id"], "tid": ids_b["tenant_id"]},
                    )
                await session.rollback()

                # Non-draft requested_status must fail CheckConstraint
                with pytest.raises(IntegrityError):
                    await session.execute(
                        text(
                            "INSERT INTO wordpress_post_mappings ("
                            "id, tenant_id, site_id, project_id, article_id, article_version, "
                            "seo_enrichment_id, seo_version, wp_post_id, wp_post_type, "
                            "requested_status, sync_status, created_at, updated_at"
                            ") VALUES ("
                            "'wpm_bad', :tid, :sid, :pid, :aid, 1, :seoid, 1, '999', "
                            "'post', 'publish', 'pending', now(), now())"
                        ),
                        {
                            "tid": ids_a["tenant_id"],
                            "sid": ids_a["site_id"],
                            "pid": ids_a["project_id"],
                            "aid": ids_a["article_id"],
                            "seoid": ids_a["seo_id"],
                        },
                    )
                await session.rollback()
        finally:
            await engine.dispose()


@pytest.mark.asyncio
async def test_cp04_force_rls_and_role_grants(test_db_url: str) -> None:
    async with _isolated_cp04_db(test_db_url, "cp04_rls") as (_, mig_async, _):
        owner_engine = create_async_engine(mig_async, future=True)

        try:
            owner_factory = async_sessionmaker(bind=owner_engine, expire_on_commit=False)
            async with owner_factory() as session:
                ids_a = await _seed_tenant_chain(session, "rlsa")
                ids_b = await _seed_tenant_chain(session, "rlsb")
                await session.execute(
                    text(
                        "INSERT INTO wordpress_site_capabilities ("
                        "id, tenant_id, site_id, rest_api_available, gutenberg_supported, "
                        "post_types_json, categories_json, tags_json, media_upload_supported, "
                        "rankmath_detected, rankmath_advertised_mode, rankmath_write_verified, "
                        "icpe_correlation_meta_advertised, icpe_correlation_meta_verified, "
                        "created_at, updated_at"
                        ") VALUES "
                        "('wpc_a', :ta, :sa, true, true, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, "
                        "false, false, 'none', false, false, false, now(), now()), "
                        "('wpc_b', :tb, :sb, true, true, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, "
                        "false, false, 'none', false, false, false, now(), now())"
                    ),
                    {
                        "ta": ids_a["tenant_id"],
                        "sa": ids_a["site_id"],
                        "tb": ids_b["tenant_id"],
                        "sb": ids_b["site_id"],
                    },
                )
                await session.execute(
                    text(
                        "INSERT INTO wordpress_sync_events ("
                        "id, tenant_id, job_id, step, status, details_json, created_at"
                        ") VALUES ('wpe_a', :ta, :ja, 'queued', 'ok', '{}'::jsonb, now())"
                    ),
                    {"ta": ids_a["tenant_id"], "ja": ids_a["job_id"]},
                )
                await session.execute(
                    text(
                        "INSERT INTO wordpress_sync_dispatch ("
                        "job_id, tenant_id, status, available_at"
                        ") VALUES (:ja, :ta, 'queued', now()), (:jb, :tb, 'queued', now())"
                    ),
                    {
                        "ja": ids_a["job_id"],
                        "ta": ids_a["tenant_id"],
                        "jb": ids_b["job_id"],
                        "tb": ids_b["tenant_id"],
                    },
                )
                await session.commit()

            # 1. Verify icpe_app_runtime (NOBYPASSRLS) sees only its tenant on RLS tables
            async with owner_factory() as r_sess:
                await r_sess.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                await r_sess.execute(
                    text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                    {"tid": ids_a["tenant_id"]},
                )
                cap_ids = (
                    (await r_sess.execute(text("SELECT id FROM wordpress_site_capabilities")))
                    .scalars()
                    .all()
                )
                assert cap_ids == ["wpc_a"]

                job_ids = (
                    (await r_sess.execute(text("SELECT id FROM wordpress_sync_jobs")))
                    .scalars()
                    .all()
                )
                assert job_ids == [ids_a["job_id"]]

                # Cross-tenant insert into RLS table must fail
                with pytest.raises(DBAPIError):
                    await r_sess.execute(
                        text(
                            "INSERT INTO wordpress_sync_events ("
                            "id, tenant_id, job_id, step, status, details_json, created_at"
                            ") VALUES ('wpe_x', :tb, :jb, 'hack', 'ok', '{}'::jsonb, now())"
                        ),
                        {"tb": ids_b["tenant_id"], "jb": ids_b["job_id"]},
                    )
                await r_sess.rollback()

                # wordpress_sync_events is append-only (UPDATE must fail for icpe_app_runtime)
                await r_sess.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                await r_sess.execute(
                    text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                    {"tid": ids_a["tenant_id"]},
                )
                with pytest.raises(DBAPIError):
                    await r_sess.execute(
                        text("UPDATE wordpress_sync_events SET step = 'mutated' WHERE id = 'wpe_a'")
                    )
                await r_sess.rollback()

                # wordpress_sync_dispatch is globally readable by icpe_app_runtime without tenant_id
                await r_sess.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                dispatch_jobs = (
                    (
                        await r_sess.execute(
                            text("SELECT job_id FROM wordpress_sync_dispatch ORDER BY job_id")
                        )
                    )
                    .scalars()
                    .all()
                )
                assert set(dispatch_jobs) == {ids_a["job_id"], ids_b["job_id"]}
                await r_sess.rollback()

            # 2. Verify icpe_mcp_readonly has ZERO access to wordpress_sync_dispatch
            async with owner_factory() as m_sess:
                await m_sess.execute(text("SET LOCAL ROLE icpe_mcp_readonly"))
                with pytest.raises(DBAPIError):
                    await m_sess.execute(text("SELECT job_id FROM wordpress_sync_dispatch"))
                await m_sess.rollback()
        finally:
            await owner_engine.dispose()
