"""CP04-PR2 Gutenberg serialization, HTML validation, and WordPress preflight tests."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.models import (
    Article,
    ArticleSeoEnrichment,
    ContentBrief,
    ContentProject,
    Site,
    SiteIntegration,
    Tenant,
    TrustedExternalSource,
)
from icpe.schemas.articles import FaqBlock, FaqItem, ImageBlock, ParagraphBlock, TableBlock
from icpe.services.gutenberg import (
    compute_word_count,
    serialize_gutenberg_blocks,
    serialize_raw_gutenberg_blocks,
    validate_gutenberg_html,
)


def test_gutenberg_new_blocks_xss_and_persian_rtl() -> None:
    blocks = [
        ParagraphBlock(content="متن فارسی با نیم‌فاصله و <script>alert(1)</script>"),
        ImageBlock(
            src="https://cdn.example.com/images/hero.webp",
            alt='تصویر "تست" <img onerror=alert(1)>',
            caption="توضیح <script>xss</script>",
        ),
        TableBlock(
            headers=["ستون ۱", "ستون <b onclick=evil()>۲</b>"],
            rows=[["مقدار الف", "مقدار & ب"]],
            caption="جدول مقایسه",
        ),
        FaqBlock(
            title="سوالات متداول",
            items=[FaqItem(question="چطور؟ <script>", answer="این‌طوری & ایمن.")],
        ),
    ]
    html_out = serialize_gutenberg_blocks(blocks, site_domain="example.com", icpe_env="production")

    assert "<!-- wp:image -->" in html_out
    assert "<!-- wp:table -->" in html_out
    assert '<!-- wp:group {"className":"icpe-faq"} -->' in html_out
    assert "<script>" not in html_out
    assert "&lt;script&gt;" in html_out
    assert "نیم\u200cفاصله" in html_out
    assert "این\u200cطوری" in html_out
    assert "application/ld+json" not in html_out
    assert validate_gutenberg_html(html_out) == []
    assert compute_word_count(blocks) > 10


def test_gutenberg_raw_fallback_and_invalid_image_urls() -> None:
    raw = [
        {"type": "core/paragraph", "content": "مقدمه فارسی"},
        {"type": "custom/callout", "content": "متن جایگزین <script>x</script>"},
        {"type": "custom/empty"},
        {"type": "core/image", "src": "data:image/png;base64,AAAA", "alt": "bad"},
        {"type": "core/image", "src": "http://127.0.0.1/secret.png", "alt": "ssrf"},
        {"type": "core/image", "src": "/relative/img.png", "alt": "rel"},
    ]
    res = serialize_raw_gutenberg_blocks(raw, site_domain="example.com", icpe_env="production")

    warn_codes = [w.code for w in res.warnings]
    err_codes = [e.code for e in res.errors]
    assert "unsupported_block_fallback" in warn_codes
    assert "unsupported_block_skipped" in warn_codes
    assert err_codes.count("invalid_image_src") == 3
    assert "&lt;script&gt;x&lt;/script&gt;" in res.serialized_html
    assert validate_gutenberg_html(res.serialized_html) == []


def test_validate_gutenberg_html_detects_malformed_and_unsafe_html() -> None:
    assert validate_gutenberg_html("<!-- wp:paragraph --><p>unclosed") != []
    assert validate_gutenberg_html("<div><p>mismatch</div></p>") != []
    assert validate_gutenberg_html("<script>alert(1)</script>") != []
    assert validate_gutenberg_html('<a href="javascript:alert(1)">x</a>') != []
    assert validate_gutenberg_html('<p onclick="alert(1)">x</p>') != []
    assert validate_gutenberg_html("<!-- wp:paragraph --><p>ok</p>") != []
    # Mismatched nested Gutenberg block comments (same open/close multiset, wrong nesting order)
    mismatched_nested = (
        "<!-- wp:group --><div><!-- wp:paragraph --><p>hi</p>"
        "<!-- /wp:group --></div><!-- /wp:paragraph -->"
    )
    nested_errors = validate_gutenberg_html(mismatched_nested)
    assert any("Mismatched Gutenberg block comment" in err for err in nested_errors)
    assert validate_gutenberg_html("<!-- /wp:paragraph -->") != []


async def _seed_preflight_project(
    db: AsyncSession,
    *,
    tenant_id: str,
    blocks_json: list[dict[str, object]],
    internal_links: list[dict[str, object]] | None = None,
    external_links: list[dict[str, object]] | None = None,
    connect_wp: bool = True,
) -> tuple[str, str, str, str, str]:
    uid = uuid.uuid4().hex[:8]
    tenant = Tenant(id=tenant_id, name=f"Tenant {tenant_id}", status="active")
    db.add(tenant)
    await db.flush()

    site = Site(
        id=f"site_{uid}",
        tenant_id=tenant_id,
        name="Persian Blog",
        domain="wp-blog.example",
        base_url="https://wp-blog.example",
        cms_type="wordpress",
        language="fa",
        status="active",
    )
    db.add(site)
    await db.flush()

    if connect_wp:
        db.add(
            SiteIntegration(
                id=f"int_{uid}",
                tenant_id=tenant_id,
                site_id=site.id,
                provider="wordpress",
                status="connected",
                config_json={"base_url": "https://wp-blog.example", "username": "bot"},
                encrypted_credentials="",
            )
        )

    db.add(
        TrustedExternalSource(
            id=f"tes_{uid}",
            tenant_id=tenant_id,
            site_id=site.id,
            domain="trusted.example.org",
            label="Trusted Ref",
            category="reference",
            language="fa",
            is_active=True,
        )
    )

    project = ContentProject(
        id=f"proj_{uid}",
        tenant_id=tenant_id,
        site_id=site.id,
        title="مقاله تست پیش‌نیاز",
        language="fa",
        status="approved",
    )
    db.add(project)
    await db.flush()

    brief = ContentBrief(
        id=f"brief_{uid}",
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=site.id,
        version=1,
        status="approved",
        eligible_for_production=True,
        brief_json={},
        cost_basis="unknown",
    )
    db.add(brief)
    await db.flush()

    article = Article(
        id=f"art_{uid}",
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=site.id,
        brief_id=brief.id,
        version=1,
        status="approved",
        ready_for_handoff=True,
        title="عنوان مقاله",
        language="fa",
        blocks_json=blocks_json,
        serialized_html="<p>init</p>",
        word_count=10,
        cost_basis="unknown",
    )
    db.add(article)
    await db.flush()

    seo = ArticleSeoEnrichment(
        id=f"seo_{uid}",
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=site.id,
        article_id=article.id,
        version=1,
        status="approved",
        ready_for_handoff=True,
        seo_title="عنوان سئو",
        meta_description="توضیحات متا",
        slug="persian-test-slug",
        robots_json={"index": True, "follow": True},
        focus_keyword="سئو",
        secondary_keywords_json=[],
        internal_links_json=internal_links or [],
        external_links_json=external_links or [],
        schema_json={},
        rank_math_payload_json={},
        seo_score=90,
        validation_results_json=[],
        validation_passed=True,
        cost_basis="unknown",
    )
    db.add(seo)
    await db.flush()

    project.approved_article_id = article.id
    project.approved_seo_enrichment_id = seo.id
    await db.commit()
    return site.id, project.id, brief.id, article.id, seo.id


@pytest.mark.asyncio
async def test_preflight_endpoint_success_staleness_links_and_isolation(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    tenant_a = "tenant-pf-a"
    tenant_b = "tenant-pf-b"
    headers_a = {"X-Tenant-Id": tenant_a, "X-Dev-User": "editor-a"}
    headers_b = {"X-Tenant-Id": tenant_b, "X-Dev-User": "owner-b"}

    site_id, project_id, brief_id, article_id, _ = await _seed_preflight_project(
        db_session,
        tenant_id=tenant_a,
        blocks_json=[
            {"type": "core/heading", "level": 2, "content": "تیتر نیم‌فاصله"},
            {"type": "core/paragraph", "content": "متن فارسی با نیم‌فاصله."},
            {
                "type": "core/image",
                "src": "https://wp-blog.example/wp-content/uploads/hero.jpg",
                "alt": "تصویر",
            },
            {"type": "core/table", "headers": ["ستون"], "rows": [["داده"]]},
            {
                "type": "core/faq",
                "title": "پرسش‌ها",
                "items": [{"question": "سوال؟", "answer": "پاسخ."}],
            },
        ],
        internal_links=[
            {
                "target_url": "https://wp-blog.example/guide/",
                "target_title": "راهنما",
                "anchor_text": "راهنما",
                "approval_status": "approved",
            }
        ],
        external_links=[
            {
                "url": "https://trusted.example.org/ref",
                "domain": "trusted.example.org",
                "anchor_text": "منبع",
                "approval_status": "approved",
            }
        ],
    )

    # 1. Valid preflight passes with Persian/RTL preserved
    resp = await api_client.post(
        f"/api/v1/projects/{project_id}/wordpress/preflight", headers=headers_a
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["blocking_errors"] == []
    assert body["language"] == "fa"
    assert "نیم\u200cفاصله" in body["serialized_html_preview"]
    assert "<!-- wp:image -->" in body["serialized_html_preview"]
    assert "<!-- wp:table -->" in body["serialized_html_preview"]

    # 2. Cross-tenant access must return 404
    iso_resp = await api_client.post(
        f"/api/v1/projects/{project_id}/wordpress/preflight", headers=headers_b
    )
    assert iso_resp.status_code == 404

    # 3. Stale article & SEO versions must produce blocking errors
    db_session.add(
        Article(
            id=f"art_v2_{uuid.uuid4().hex[:6]}",
            tenant_id=tenant_a,
            project_id=project_id,
            site_id=site_id,
            brief_id=brief_id,
            version=2,
            status="draft",
            ready_for_handoff=False,
            title="نسخه جدید",
            language="fa",
            blocks_json=[{"type": "core/paragraph", "content": "v2"}],
            serialized_html="<p>v2</p>",
            word_count=1,
            cost_basis="unknown",
        )
    )
    db_session.add(
        ArticleSeoEnrichment(
            id=f"seo_v2_{uuid.uuid4().hex[:6]}",
            tenant_id=tenant_a,
            project_id=project_id,
            site_id=site_id,
            article_id=article_id,
            version=2,
            status="draft",
            ready_for_handoff=False,
            seo_title="سئو جدید",
            meta_description="متا",
            slug="slug-v2",
            robots_json={},
            focus_keyword="سئو",
            secondary_keywords_json=[],
            internal_links_json=[],
            external_links_json=[],
            schema_json={},
            rank_math_payload_json={},
            seo_score=80,
            validation_results_json=[],
            validation_passed=False,
            cost_basis="unknown",
        )
    )
    await db_session.commit()

    stale_resp = await api_client.post(
        f"/api/v1/projects/{project_id}/wordpress/preflight", headers=headers_a
    )
    assert stale_resp.status_code == 200
    stale_codes = {e["code"] for e in stale_resp.json()["blocking_errors"]}
    assert stale_resp.json()["ok"] is False
    assert "stale_article_version" in stale_codes
    assert "stale_seo_version" in stale_codes


@pytest.mark.asyncio
async def test_preflight_blocks_unapproved_links_and_bad_images(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    tenant_a = "tenant-pf-bad"
    headers_a = {"X-Tenant-Id": tenant_a, "X-Dev-User": "editor-a"}

    _, project_id, _, _, _ = await _seed_preflight_project(
        db_session,
        tenant_id=tenant_a,
        blocks_json=[
            {"type": "core/image", "src": "data:image/png;base64,AAAA", "alt": "bad"},
        ],
        internal_links=[
            {
                "target_url": "https://wp-blog.example/pending-post/",
                "target_title": "پست",
                "anchor_text": "پست",
                "approval_status": "pending",
            }
        ],
        external_links=[
            {
                "url": "https://untrusted.example.net/article",
                "domain": "untrusted.example.net",
                "anchor_text": "خارجی",
                "approval_status": "pending",
            }
        ],
        connect_wp=False,
    )

    resp = await api_client.post(
        f"/api/v1/projects/{project_id}/wordpress/preflight", headers=headers_a
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    codes = {e["code"] for e in data["blocking_errors"]}
    assert {
        "wordpress_not_connected",
        "invalid_image_src",
        "unapproved_internal_link",
        "unapproved_external_link",
        "untrusted_external_domain",
    }.issubset(codes)


@pytest.mark.asyncio
async def test_preflight_blocks_internal_link_scheme_and_protocol_relative_bypasses(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    tenant_a = "tenant-pf-int-bypass"
    headers_a = {"X-Tenant-Id": tenant_a, "X-Dev-User": "editor-a"}

    _, project_id, _, _, _ = await _seed_preflight_project(
        db_session,
        tenant_id=tenant_a,
        blocks_json=[{"type": "core/paragraph", "content": "محتوای معتبر"}],
        internal_links=[
            {
                "target_url": "javascript:alert(1)",
                "target_title": "XSS",
                "anchor_text": "XSS",
                "approval_status": "approved",
            },
            {
                "target_url": "//attacker.example/phish",
                "target_title": "Proto-rel",
                "anchor_text": "Proto-rel",
                "approval_status": "approved",
            },
            {
                "target_url": "https://evil.example/steal",
                "target_title": "External",
                "anchor_text": "External",
                "approval_status": "approved",
            },
            {
                "target_url": "/safe-internal-guide/",
                "target_title": "Safe Relative",
                "anchor_text": "Safe Relative",
                "approval_status": "approved",
            },
        ],
    )

    resp = await api_client.post(
        f"/api/v1/projects/{project_id}/wordpress/preflight", headers=headers_a
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    by_field = {e["field"]: e["code"] for e in data["blocking_errors"]}
    assert by_field.get("internal_links_json[0]") == "unsafe_internal_link"
    assert by_field.get("internal_links_json[1]") == "unsafe_internal_link"
    assert by_field.get("internal_links_json[2]") == "invalid_internal_link_domain"
    assert "internal_links_json[3]" not in by_field
