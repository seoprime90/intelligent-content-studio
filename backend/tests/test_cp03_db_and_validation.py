"""Backend tests for CP-03 DB models, migration 0008, RLS, FKs, SEO validation, and schema."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from icpe.config import derive_sync_database_url, get_settings
from icpe.db.models import (
    Article,
    ArticleSeoEnrichment,
    ContentBrief,
    ContentProject,
)
from icpe.repositories import (
    SeoEnrichmentRepository,
    SiteRepository,
    TrustedSourceRepository,
    ValidationConflictError,
)
from icpe.schemas.seo import ExternalLinkItem, InternalLinkItem, RobotsDirective
from icpe.security import CredentialVault
from icpe.services.gutenberg import serialize_gutenberg_blocks
from icpe.services.seo_validation import (
    build_article_schema_json,
    build_rank_math_payload,
    extract_domain,
    normalize_seo_text,
    normalize_slug,
    validate_seo_enrichment,
)


def _sample_blocks() -> list[dict[str, Any]]:
    return [
        {
            "type": "core/paragraph",
            "content": (
                "انتخاب کفش کوهنوردی مناسب مهم‌ترین قدم برای پیمایش امن مسیرهای کوهستانی است."
            ),
        },
        {"type": "core/heading", "level": 2, "content": "راهنمای خرید کفش کوهنوردی"},
        {
            "type": "core/paragraph",
            "content": "در هنگام خرید باید به زیره ویبرام و ضدآب بودن رویه توجه ویژه داشت.",
        },
    ]


async def _seed_article_graph(db: AsyncSession, tenant_id: str) -> dict[str, str]:
    site_repo = SiteRepository(CredentialVault())
    site = await site_repo.create_site(
        db, tenant_id=tenant_id, name="CP03 Site", domain=f"{tenant_id}.example"
    )
    project = ContentProject(
        tenant_id=tenant_id,
        site_id=site.id,
        title="پروژه سئو کفش کوهنوردی",
        status="approved",
        language="fa",
    )
    db.add(project)
    await db.flush()

    brief = ContentBrief(
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=site.id,
        version=1,
        status="approved",
        eligible_for_production=True,
        brief_json={"search_goal": "آموزش انتخاب کفش کوهنوردی"},
    )
    db.add(brief)
    await db.flush()
    project.approved_brief_id = brief.id

    blocks = _sample_blocks()
    article = Article(
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=site.id,
        brief_id=brief.id,
        version=1,
        status="approved",
        ready_for_handoff=True,
        title="راهنمای جامع خرید کفش کوهنوردی",
        slug="راهنمای-خرید-کفش-کوهنوردی",
        excerpt="چگونه بهترین کفش کوهنوردی را انتخاب کنیم؟",
        language="fa",
        blocks_json=blocks,
        serialized_html=serialize_gutenberg_blocks([]),
        word_count=32,
        cost_basis="unknown",
    )
    db.add(article)
    await db.flush()
    project.approved_article_id = article.id
    await db.commit()
    return {
        "site_id": site.id,
        "project_id": project.id,
        "brief_id": brief.id,
        "article_id": article.id,
    }


def test_persian_normalization_slug_and_domain_extraction() -> None:
    assert normalize_seo_text("كفش كوهنوردي\u200c") == "کفش کوهنوردی"
    assert normalize_slug("راهنمای خرید كفش کوهنوردي! 2026") == "راهنمای-خرید-کفش-کوهنوردی-2026"
    assert normalize_slug("", fallback_title="تیتر   مقاله") == "تیتر-مقاله"
    assert extract_domain("https://WWW.Example.IR/path?x=1") == "example.ir"
    assert extract_domain("who.int") == "who.int"


def test_deterministic_seo_validation_schema_and_rankmath_payload() -> None:
    schema_json = build_article_schema_json(
        seo_title="راهنمای جامع خرید کفش کوهنوردی حرفه‌ای و ضدآب",
        meta_description=(
            "در این راهنمای جامع با نکات مهم انتخاب و خرید کفش کوهنوردی مناسب، "
            "بررسی زیره ویبرام، گورتکس و سایزبندی استاندارد برای صعودهای ایمن آشنا شوید."
        ),
        slug="راهنمای-خرید-کفش-کوهنوردی",
        language="fa",
        focus_keyword="کفش کوهنوردی",
        secondary_keywords=["خرید کفش کوه", "کفش ضدآب"],
        word_count=850,
        site_url="https://example.ir",
        site_name="فروشگاه کوهستان",
        faq_items=[{"question": "بهترین زیره کفش کوهنوردی چیست؟", "answer": "زیره ویبرام."}],
    )
    assert schema_json["@context"] == "https://schema.org"
    graph_types = {node["@type"] for node in schema_json["@graph"]}
    assert graph_types == {"Article", "BreadcrumbList", "FAQPage"}

    report = validate_seo_enrichment(
        seo_title="راهنمای جامع خرید کفش کوهنوردی حرفه‌ای و ضدآب",
        meta_description=(
            "در این راهنمای جامع با نکات مهم انتخاب و خرید کفش کوهنوردی مناسب، "
            "بررسی زیره ویبرام، گورتکس و سایزبندی استاندارد برای صعودهای ایمن آشنا شوید."
        ),
        slug="راهنمای-خرید-کفش-کوهنوردی",
        focus_keyword="کفش کوهنوردی",
        blocks=_sample_blocks(),
        internal_links=[
            InternalLinkItem(
                target_page_id="pg_1",
                target_url="https://example.ir/boots",
                target_title="انواع کفش",
                anchor_text="کفش کوهنوردی",
                origin="deterministic",
                approval_status="auto_approved",
            )
        ],
        external_links=[],
        schema_json=schema_json,
    )
    assert report.passed is True
    assert report.score == 100

    rm_payload = build_rank_math_payload(
        seo_title="راهنمای جامع خرید کفش کوهنوردی حرفه‌ای و ضدآب",
        meta_description="توضیحات متا",
        slug="راهنمای-خرید-کفش-کوهنوردی",
        canonical_url="https://example.ir/راهنمای-خرید-کفش-کوهنوردی",
        robots=RobotsDirective(index=True, follow=False),
        focus_keyword="کفش کوهنوردی",
        secondary_keywords=["کفش ضدآب"],
        seo_score=report.score,
        schema_json=schema_json,
    )
    assert rm_payload["rank_math_focus_keyword"] == "کفش کوهنوردی, کفش ضدآب"
    assert rm_payload["rank_math_robots"] == ["index", "nofollow"]
    assert rm_payload["rank_math_seo_score"] == 100
    assert rm_payload["schema_json_ld"] == schema_json


def test_pending_ai_links_block_validation_pass() -> None:
    schema_json = build_article_schema_json(
        seo_title="راهنمای جامع خرید کفش کوهنوردی حرفه‌ای و ضدآب",
        meta_description=(
            "در این راهنمای جامع با نکات مهم انتخاب و خرید کفش کوهنوردی مناسب، "
            "بررسی زیره ویبرام، گورتکس و سایزبندی استاندارد برای صعودهای ایمن آشنا شوید."
        ),
        slug="راهنمای-خرید-کفش-کوهنوردی",
        language="fa",
        focus_keyword="کفش کوهنوردی",
        secondary_keywords=[],
        word_count=32,
    )
    report = validate_seo_enrichment(
        seo_title="راهنمای جامع خرید کفش کوهنوردی حرفه‌ای و ضدآب",
        meta_description=(
            "در این راهنمای جامع با نکات مهم انتخاب و خرید کفش کوهنوردی مناسب، "
            "بررسی زیره ویبرام، گورتکس و سایزبندی استاندارد برای صعودهای ایمن آشنا شوید."
        ),
        slug="راهنمای-خرید-کفش-کوهنوردی",
        focus_keyword="کفش کوهنوردی",
        blocks=_sample_blocks(),
        internal_links=[],
        external_links=[
            ExternalLinkItem(
                url="https://who.int/guide",
                domain="who.int",
                anchor_text="راهنمای ایمنی",
                origin="ai_suggested",
                is_trusted_source=True,
                approval_status="pending",
            )
        ],
        schema_json=schema_json,
    )
    assert report.passed is False
    link_check = next(c for c in report.checks if c.code == "link_approvals_complete")
    assert link_check.status == "fail"


@pytest.mark.asyncio
async def test_cp03_composite_fks_rls_and_unique_constraints(db_engine: AsyncEngine) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids_a = await _seed_article_graph(session, "tenant-cp03-a")
        ids_b = await _seed_article_graph(session, "tenant-cp03-b")

    seo_repo = SeoEnrichmentRepository()
    src_repo = TrustedSourceRepository()

    async with factory() as session:
        # 1. Cross-tenant composite FK rejection
        bad_seo = ArticleSeoEnrichment(
            tenant_id="tenant-cp03-b",
            project_id=ids_a["project_id"],
            site_id=ids_a["site_id"],
            article_id=ids_a["article_id"],
            version=1,
            seo_title="Cross-tenant test",
            meta_description="Cross-tenant test description",
            slug="cross-tenant",
            robots_json={"index": True, "follow": True},
            focus_keyword="test",
            secondary_keywords_json=[],
            internal_links_json=[],
            external_links_json=[],
            schema_json={},
            rank_math_payload_json={},
            seo_score=0,
            validation_results_json=[],
            validation_passed=False,
        )
        session.add(bad_seo)
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

        # 3. Create valid v1 enrichment and verify duplicate version conflict mapping
        v1 = await seo_repo.create_enrichment(
            session,
            tenant_id="tenant-cp03-a",
            project_id=ids_a["project_id"],
            site_id=ids_a["site_id"],
            article_id=ids_a["article_id"],
            version=1,
            seo_title="عنوان سئو نسخه ۱",
            meta_description="توضیحات متا نسخه ۱",
            slug="seo-v1",
            canonical_url=None,
            robots_json={"index": True, "follow": True},
            focus_keyword="کفش کوهنوردی",
            secondary_keywords_json=[],
            internal_links_json=[],
            external_links_json=[],
            schema_json={"@context": "https://schema.org", "@graph": []},
            rank_math_payload_json={},
            seo_score=80,
            validation_results_json=[],
            validation_passed=True,
        )
        v1.status = "approved"
        v1.ready_for_handoff = True
        await session.commit()

        with pytest.raises(ValidationConflictError):
            async with session.begin_nested():
                await seo_repo.create_enrichment(
                    session,
                    tenant_id="tenant-cp03-a",
                    project_id=ids_a["project_id"],
                    site_id=ids_a["site_id"],
                    article_id=ids_a["article_id"],
                    version=1,
                    seo_title="نسخه تکراری",
                    meta_description="",
                    slug="dup-v1",
                    canonical_url=None,
                    robots_json={},
                    focus_keyword="",
                    secondary_keywords_json=[],
                    internal_links_json=[],
                    external_links_json=[],
                    schema_json={},
                    rank_math_payload_json={},
                    seo_score=0,
                    validation_results_json=[],
                    validation_passed=False,
                )

        # 4. Partial unique index uq_seo_one_ready_per_article rejects second ready_for_handoff
        v2 = await seo_repo.create_enrichment(
            session,
            tenant_id="tenant-cp03-a",
            project_id=ids_a["project_id"],
            site_id=ids_a["site_id"],
            article_id=ids_a["article_id"],
            version=2,
            seo_title="عنوان سئو نسخه ۲",
            meta_description="توضیحات متا نسخه ۲",
            slug="seo-v2",
            canonical_url=None,
            robots_json={"index": True, "follow": True},
            focus_keyword="کفش کوهنوردی",
            secondary_keywords_json=[],
            internal_links_json=[],
            external_links_json=[],
            schema_json={"@context": "https://schema.org", "@graph": []},
            rank_math_payload_json={},
            seo_score=85,
            validation_results_json=[],
            validation_passed=True,
        )
        v2.status = "approved"
        v2.ready_for_handoff = True
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

        # 5. TrustedExternalSource uniqueness & tenant isolation
        src = await src_repo.create_source(
            session,
            tenant_id="tenant-cp03-a",
            site_id=ids_a["site_id"],
            domain="https://WWW.WHO.INT/health",
            label="WHO",
            category="health",
            language="en",
        )
        assert src.domain == "who.int"
        await session.commit()

        with pytest.raises(ValidationConflictError):
            async with session.begin_nested():
                await src_repo.create_source(
                    session,
                    tenant_id="tenant-cp03-a",
                    site_id=ids_a["site_id"],
                    domain="who.int",
                    label="Duplicate WHO",
                )

        tenant_b_sources = await src_repo.list_sources(
            session, tenant_id="tenant-cp03-b", site_id=ids_b["site_id"]
        )
        assert tenant_b_sources == []
        listed_a = await seo_repo.list_enrichments(
            session,
            tenant_id="tenant-cp03-a",
            project_id=ids_a["project_id"],
            article_id=ids_a["article_id"],
        )
        assert len(listed_a) == 1
        assert (
            await session.execute(
                select(ArticleSeoEnrichment).where(
                    ArticleSeoEnrichment.tenant_id == "tenant-cp03-b"
                )
            )
        ).scalars().all() == []


@pytest.mark.asyncio
async def test_cp03_alembic_0008_rls_and_downgrade_cycle() -> None:
    base_url = os.environ.get("ICPE_TEST_DATABASE_URL") or get_settings().database_url
    parsed = make_url(base_url)
    if not parsed.drivername.startswith("postgresql"):
        pytest.skip("PostgreSQL required for Alembic 0008 RLS test")

    isolated_db = f"{parsed.database or 'icpe_test'}_cp03_rls"
    admin_sync_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    mig_async_url = parsed.set(database=isolated_db).render_as_string(hide_password=False)
    mig_sync_url = derive_sync_database_url(mig_async_url)

    with psycopg.connect(admin_sync_url, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {isolated_db}")

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    prev_db = os.environ.get("DATABASE_URL")
    prev_sync = os.environ.get("DATABASE_URL_SYNC")
    try:
        os.environ["DATABASE_URL"] = mig_async_url
        os.environ["DATABASE_URL_SYNC"] = mig_sync_url
        get_settings.cache_clear()
        command.upgrade(cfg, "head")

        engine = create_async_engine(mig_async_url)
        rls_role = "icpe_cp03_rls_tester"
        try:
            async with engine.begin() as conn:
                rls_rows = (
                    await conn.execute(
                        text(
                            "SELECT tablename, rowsecurity FROM pg_tables "
                            "WHERE schemaname = 'public' "
                            "AND tablename IN "
                            "('article_seo_enrichments', 'trusted_external_sources')"
                        )
                    )
                ).all()
                assert {r[0]: r[1] for r in rls_rows} == {
                    "article_seo_enrichments": True,
                    "trusted_external_sources": True,
                }
                pol_rows = (
                    await conn.execute(
                        text(
                            "SELECT tablename, policyname, cmd FROM pg_policies "
                            "WHERE schemaname = 'public' "
                            "AND tablename IN "
                            "('article_seo_enrichments', 'trusted_external_sources')"
                        )
                    )
                ).all()
                assert {(r[0], r[1], r[2]) for r in pol_rows} == {
                    (
                        "article_seo_enrichments",
                        "article_seo_enrichments_tenant_isolation",
                        "ALL",
                    ),
                    (
                        "trusted_external_sources",
                        "trusted_external_sources_tenant_isolation",
                        "ALL",
                    ),
                }

                # Verify FORCE ROW LEVEL SECURITY is enabled on both tables
                force_rows = (
                    await conn.execute(
                        text(
                            "SELECT relname, relforcerowsecurity FROM pg_class "
                            "WHERE relname IN "
                            "('article_seo_enrichments', 'trusted_external_sources')"
                        )
                    )
                ).all()
                assert {r[0]: r[1] for r in force_rows} == {
                    "article_seo_enrichments": True,
                    "trusted_external_sources": True,
                }

                # Create isolated non-owner NOBYPASSRLS role with exact runtime privileges
                await conn.execute(
                    text(
                        f"DO $$ BEGIN "
                        f"IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{rls_role}') "
                        f"THEN CREATE ROLE {rls_role} NOSUPERUSER NOCREATEDB NOCREATEROLE "
                        f"NOBYPASSRLS; END IF; END $$;"
                    )
                )
                for grant_sql in (
                    f"GRANT USAGE ON SCHEMA public TO {rls_role}",
                    f"GRANT SELECT ON sites, content_projects, articles TO {rls_role}",
                    (
                        f"GRANT SELECT, INSERT, UPDATE, DELETE "
                        f"ON trusted_external_sources TO {rls_role}"
                    ),
                    f"GRANT SELECT, INSERT, UPDATE ON article_seo_enrichments TO {rls_role}",
                ):
                    await conn.execute(text(grant_sql))

                # Verify icpe_app_runtime (if present) lacks DELETE on article_seo_enrichments
                has_runtime = (
                    await conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime'")
                    )
                ).scalar_one_or_none()
                if has_runtime:
                    privs = (
                        await conn.execute(
                            text(
                                "SELECT has_table_privilege('icpe_app_runtime', "
                                "'article_seo_enrichments', 'DELETE'), "
                                "rolbypassrls FROM pg_roles WHERE rolname = 'icpe_app_runtime'"
                            )
                        )
                    ).one()
                    assert privs[0] is False
                    assert privs[1] is False

            # Seed Tenant A and Tenant B data in separate tenant-scoped sessions
            mig_factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
            async with mig_factory() as s_a:
                await s_a.execute(text("SET LOCAL app.current_tenant_id = 'tenant-rls-a'"))
                ids_a = await _seed_article_graph(s_a, "tenant-rls-a")
            async with mig_factory() as s_b:
                await s_b.execute(text("SET LOCAL app.current_tenant_id = 'tenant-rls-b'"))
                ids_b = await _seed_article_graph(s_b, "tenant-rls-b")

            seo_repo = SeoEnrichmentRepository()
            src_repo = TrustedSourceRepository()
            async with mig_factory() as s_a:
                await s_a.execute(text("SET LOCAL app.current_tenant_id = 'tenant-rls-a'"))
                seo_a = await seo_repo.create_enrichment(
                    s_a,
                    tenant_id="tenant-rls-a",
                    project_id=ids_a["project_id"],
                    site_id=ids_a["site_id"],
                    article_id=ids_a["article_id"],
                    version=1,
                    seo_title="عنوان سئو الف",
                    meta_description="توضیحات الف",
                    slug="slug-a",
                    canonical_url=None,
                    robots_json={"index": True, "follow": True},
                    focus_keyword="کلیدواژه الف",
                    secondary_keywords_json=[],
                    internal_links_json=[],
                    external_links_json=[],
                    schema_json={"@context": "https://schema.org", "@graph": []},
                    rank_math_payload_json={},
                    seo_score=80,
                    validation_results_json=[],
                    validation_passed=True,
                )
                src_a = await src_repo.create_source(
                    s_a,
                    tenant_id="tenant-rls-a",
                    site_id=ids_a["site_id"],
                    domain="example-a.ir",
                    label="Source A",
                )
                await s_a.commit()

            async with mig_factory() as s_b:
                await s_b.execute(text("SET LOCAL app.current_tenant_id = 'tenant-rls-b'"))
                seo_b = await seo_repo.create_enrichment(
                    s_b,
                    tenant_id="tenant-rls-b",
                    project_id=ids_b["project_id"],
                    site_id=ids_b["site_id"],
                    article_id=ids_b["article_id"],
                    version=1,
                    seo_title="عنوان سئو ب",
                    meta_description="توضیحات ب",
                    slug="slug-b",
                    canonical_url=None,
                    robots_json={"index": True, "follow": True},
                    focus_keyword="کلیدواژه ب",
                    secondary_keywords_json=[],
                    internal_links_json=[],
                    external_links_json=[],
                    schema_json={"@context": "https://schema.org", "@graph": []},
                    rank_math_payload_json={},
                    seo_score=85,
                    validation_results_json=[],
                    validation_passed=True,
                )
                src_b = await src_repo.create_source(
                    s_b,
                    tenant_id="tenant-rls-b",
                    site_id=ids_b["site_id"],
                    domain="example-b.ir",
                    label="Source B",
                )
                await s_b.commit()

            # Enforce immutability & live RLS as non-owner NOBYPASSRLS role in Tenant A context
            async with engine.begin() as conn:
                await conn.execute(text(f"SET LOCAL ROLE {rls_role}"))
                await conn.execute(text("SET LOCAL app.current_tenant_id = 'tenant-rls-a'"))

                # 1. Tenant A sees only Tenant A rows
                visible_seo = (
                    (await conn.execute(text("SELECT id FROM article_seo_enrichments")))
                    .scalars()
                    .all()
                )
                assert visible_seo == [seo_a.id]
                visible_src = (
                    (await conn.execute(text("SELECT id FROM trusted_external_sources")))
                    .scalars()
                    .all()
                )
                assert visible_src == [src_a.id]

                # 2. Tenant A cannot insert rows for Tenant B
                with pytest.raises(DBAPIError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text(
                                "INSERT INTO trusted_external_sources "
                                "(id, tenant_id, site_id, domain, label, category, language, "
                                "is_active, created_at, updated_at) "
                                "VALUES ('tes_bad', 'tenant-rls-b', NULL, 'bad.ir', 'Bad', "
                                "'general', 'fa', true, now(), now())"
                            )
                        )

                with pytest.raises(DBAPIError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text(
                                "INSERT INTO article_seo_enrichments "
                                "(id, tenant_id, project_id, site_id, article_id, version, "
                                "status, ready_for_handoff, seo_title, meta_description, slug, "
                                "robots_json, focus_keyword, secondary_keywords_json, "
                                "internal_links_json, external_links_json, schema_json, "
                                "rank_math_payload_json, seo_score, validation_results_json, "
                                "validation_passed, cost_basis, created_at, updated_at) "
                                "VALUES ('seo_bad', 'tenant-rls-b', :p, :s, :a, 2, 'draft', "
                                "false, 'x', 'y', 'z', '{}', 'k', '[]', '[]', '[]', '{}', '{}', "
                                "0, '[]', false, 'unknown', now(), now())"
                            ),
                            {
                                "p": ids_b["project_id"],
                                "s": ids_b["site_id"],
                                "a": ids_b["article_id"],
                            },
                        )

                # 3. Tenant A cannot update Tenant B rows
                upd_other_seo = await conn.execute(
                    text("UPDATE article_seo_enrichments SET status = 'rejected' WHERE id = :id"),
                    {"id": seo_b.id},
                )
                assert upd_other_seo.rowcount == 0
                upd_other_src = await conn.execute(
                    text("UPDATE trusted_external_sources SET label = 'hacked' WHERE id = :id"),
                    {"id": src_b.id},
                )
                assert upd_other_src.rowcount == 0

                # 4. Tenant A can update its own mutable trusted source
                upd_own_src = await conn.execute(
                    text("UPDATE trusted_external_sources SET label = 'Source A+' WHERE id = :id"),
                    {"id": src_a.id},
                )
                assert upd_own_src.rowcount == 1

                # 5. Immutability: Tenant A cannot modify immutable SEO fields or delete revisions
                with pytest.raises(DBAPIError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text(
                                "UPDATE article_seo_enrichments "
                                "SET seo_title = 'tampered' WHERE id = :id"
                            ),
                            {"id": seo_a.id},
                        )
                with pytest.raises(DBAPIError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text(
                                "UPDATE article_seo_enrichments "
                                "SET schema_json = '{}' WHERE id = :id"
                            ),
                            {"id": seo_a.id},
                        )
                with pytest.raises(DBAPIError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text("DELETE FROM article_seo_enrichments WHERE id = :id"),
                            {"id": seo_a.id},
                        )

                # 6. Permitted workflow/audit transition succeeds on validated, approved own row
                upd_workflow = await conn.execute(
                    text(
                        "UPDATE article_seo_enrichments "
                        "SET status = 'approved', ready_for_handoff = true, "
                        "reviewed_by = 'editor-1', decision_note = 'approved' "
                        "WHERE id = :id"
                    ),
                    {"id": seo_a.id},
                )
                assert upd_workflow.rowcount == 1

                # 7. Already-ready revision cannot transition to a non-approved state
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text(
                                "UPDATE article_seo_enrichments "
                                "SET status = 'rejected' WHERE id = :id"
                            ),
                            {"id": seo_a.id},
                        )

                # 8. Unvalidated revision cannot become ready_for_handoff
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text(
                                "INSERT INTO article_seo_enrichments "
                                "(id, tenant_id, project_id, site_id, article_id, version, "
                                "status, ready_for_handoff, seo_title, meta_description, slug, "
                                "robots_json, focus_keyword, secondary_keywords_json, "
                                "internal_links_json, external_links_json, schema_json, "
                                "rank_math_payload_json, seo_score, validation_results_json, "
                                "validation_passed, cost_basis, created_at, updated_at) "
                                "VALUES ('seo_unval', 'tenant-rls-a', :p, :s, :a, 2, 'approved', "
                                "true, 'x', 'y', 'z', '{}', 'k', '[]', '[]', '[]', '{}', '{}', "
                                "0, '[]', false, 'unknown', now(), now())"
                            ),
                            {
                                "p": ids_a["project_id"],
                                "s": ids_a["site_id"],
                                "a": ids_a["article_id"],
                            },
                        )

                # 9. Non-approved revision (even if validated) cannot become ready_for_handoff
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text(
                                "INSERT INTO article_seo_enrichments "
                                "(id, tenant_id, project_id, site_id, article_id, version, "
                                "status, ready_for_handoff, seo_title, meta_description, slug, "
                                "robots_json, focus_keyword, secondary_keywords_json, "
                                "internal_links_json, external_links_json, schema_json, "
                                "rank_math_payload_json, seo_score, validation_results_json, "
                                "validation_passed, cost_basis, created_at, updated_at) "
                                "VALUES ('seo_nonapp', 'tenant-rls-a', :p, :s, :a, 3, 'draft', "
                                "true, 'x', 'y', 'z', '{}', 'k', '[]', '[]', '[]', '{}', '{}', "
                                "90, '[]', true, 'unknown', now(), now())"
                            ),
                            {
                                "p": ids_a["project_id"],
                                "s": ids_a["site_id"],
                                "a": ids_a["article_id"],
                            },
                        )
        finally:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        f"DO $$ BEGIN "
                        f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{rls_role}') THEN "
                        f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {rls_role}; "
                        f"REVOKE USAGE ON SCHEMA public FROM {rls_role}; "
                        f"DROP ROLE {rls_role}; "
                        f"END IF; END $$;"
                    )
                )
            await engine.dispose()

        command.downgrade(cfg, "0007_cp02_articles")
        command.upgrade(cfg, "head")
    finally:
        if prev_db is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db
        if prev_sync is None:
            os.environ.pop("DATABASE_URL_SYNC", None)
        else:
            os.environ["DATABASE_URL_SYNC"] = prev_sync
        get_settings.cache_clear()
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")
