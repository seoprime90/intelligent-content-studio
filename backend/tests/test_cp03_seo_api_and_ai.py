"""Backend tests for CP-03 AI SEO Enrichment, Hybrid Linking, Trusted Sources, and APIs."""

from __future__ import annotations

import json
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from icpe.ai.capabilities import AICapabilityType
from icpe.ai.contracts import (
    LLMTextResponse,
    ProviderCapabilityDecl,
    ProviderHealthResult,
    TokenUsage,
)
from icpe.ai.exceptions import AIProviderError
from icpe.ai.registry import ProviderRegistry
from icpe.db.models import (
    Article,
    ArticleSeoEnrichment,
    ContentBrief,
    ContentPage,
    ContentProject,
    TrustedExternalSource,
)
from icpe.repositories import SiteRepository
from icpe.security import CredentialVault, TenantContext, get_tenant_context
from icpe.services.gutenberg import serialize_gutenberg_blocks


class _MockSeoLLM:
    vendor = "9router"

    def __init__(self, mode: str = "success", extra_page_id: str = "pg_ai") -> None:
        self._mode = mode
        self._extra_page_id = extra_page_id

    def declared_capabilities(self) -> list[ProviderCapabilityDecl]:
        return [
            ProviderCapabilityDecl(
                capability=AICapabilityType.TEXT_GENERATION,
                input_formats=("text", "json"),
                output_formats=("json",),
            )
        ]

    async def health_check(self, model_key: str | None = None) -> ProviderHealthResult:
        return ProviderHealthResult(ok=True, status="healthy", message="ok", latency_ms=5)

    async def generate_text(
        self,
        *,
        model_key: str,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        temperature: float = 0.2,
        timeout_seconds: float = 20.0,
    ) -> LLMTextResponse:
        if self._mode == "timeout":
            raise AIProviderError("Timed out", code="timeout", retryable=False)
        if self._mode == "malformed":
            return LLMTextResponse(
                text="{not-valid-json",
                parsed_json=None,
                model_used=model_key,
                usage=TokenUsage(input_tokens=20, output_tokens=5),
            )

        if "candidate pages" in system_prompt:
            payload: dict[str, Any] = {
                "suggestions": [
                    {
                        "target_page_id": self._extra_page_id,
                        "anchor_text": "راهنمای کوله پشتی",
                    },
                    {
                        "target_page_id": "pg_hallucinated_999",
                        "anchor_text": "لینک جعلی",
                    },
                ]
            }
            return LLMTextResponse(
                text=json.dumps(payload, ensure_ascii=False),
                parsed_json=payload,
                model_used=model_key,
                usage=TokenUsage(input_tokens=150, output_tokens=60, measured_cost_usd=0.004),
            )

        if "allowed trusted domains" in system_prompt:
            ext_payload: dict[str, Any] = {
                "suggestions": [
                    {
                        "url": "https://who.int/mountain-safety",
                        "anchor_text": "استاندارد ایمنی کوهستان",
                        "title": "WHO Safety",
                    },
                    {
                        "url": "https://untrusted-spam.example/bad",
                        "anchor_text": "لینک نامعتبر",
                        "title": "Spam",
                    },
                ]
            }
            return LLMTextResponse(
                text=json.dumps(ext_payload, ensure_ascii=False),
                parsed_json=ext_payload,
                model_used=model_key,
                usage=TokenUsage(input_tokens=120, output_tokens=50, measured_cost_usd=0.003),
            )

        meta_payload: dict[str, Any] = {
            "seo_title": "راهنمای جامع خرید کفش کوهنوردی حرفه‌ای و ضدآب",
            "meta_description": (
                "در این راهنمای جامع با نکات مهم انتخاب و خرید کفش کوهنوردی مناسب، "
                "بررسی زیره ویبرام و سایزبندی استاندارد برای صعودهای ایمن آشنا شوید."
            ),
            "slug": "راهنمای-خرید-کفش-کوهنوردی",
            "focus_keyword": "کفش کوهنوردی",
            "secondary_keywords": ["خرید کفش کوه", "کفش ضدآب"],
        }
        return LLMTextResponse(
            text=json.dumps(meta_payload, ensure_ascii=False),
            parsed_json=meta_payload,
            model_used=model_key,
            usage=TokenUsage(input_tokens=300, output_tokens=140, measured_cost_usd=0.012),
        )


async def _enable_nine_router(api_client: AsyncClient, headers: dict[str, str]) -> None:
    provs_res = await api_client.get("/api/v1/ai/providers", headers=headers)
    assert provs_res.status_code == 200
    nr = next(p for p in provs_res.json() if p["vendor"] == "9router")
    patch_res = await api_client.patch(
        f"/api/v1/ai/providers/{nr['id']}",
        json={"is_enabled": True},
        headers=headers,
    )
    assert patch_res.status_code == 200


async def _seed_seo_fixture(
    db: AsyncSession, tenant_id: str, *, article_status: str = "approved"
) -> dict[str, str]:
    site_repo = SiteRepository(CredentialVault())
    site = await site_repo.create_site(
        db, tenant_id=tenant_id, name="کوهستان", domain=f"{tenant_id}.example"
    )
    det_page = ContentPage(
        tenant_id=tenant_id,
        site_id=site.id,
        external_id="101",
        content_type="post",
        wp_status="publish",
        url=f"https://{site.domain}/vibram-sole-guide",
        slug="vibram-sole-guide",
        title="بررسی زیره ویبرام در کفش کوهنوردی",
        focus_keyword="زیره ویبرام",
        rankmath_source="none",
    )
    ai_page = ContentPage(
        tenant_id=tenant_id,
        site_id=site.id,
        external_id="102",
        content_type="post",
        wp_status="publish",
        url=f"https://{site.domain}/backpack-guide",
        slug="backpack-guide",
        title="راهنمای انتخاب کوله پشتی کوهنوردی",
        focus_keyword="کوله پشتی کوهنوردی",
        rankmath_source="none",
    )
    self_page = ContentPage(
        tenant_id=tenant_id,
        site_id=site.id,
        external_id="103",
        content_type="post",
        wp_status="publish",
        url=f"https://{site.domain}/hiking-shoes",
        slug="راهنمای-خرید-کفش-کوهنوردی",
        title="راهنمای خرید کفش کوهنوردی",
        focus_keyword="کفش کوهنوردی",
        rankmath_source="none",
    )
    trusted = TrustedExternalSource(
        tenant_id=tenant_id,
        site_id=site.id,
        domain="who.int",
        label="World Health Organization",
        category="health",
        language="en",
    )
    db.add_all([det_page, ai_page, self_page, trusted])

    project = ContentProject(
        tenant_id=tenant_id,
        site_id=site.id,
        title="پروژه کفش کوهنوردی",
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
        brief_json={
            "search_goal": "آموزش انتخاب کفش کوهنوردی",
            "faq_questions": [{"question": "زیره ویبرام چیست؟", "answer": "زیره مقاوم کوهستان."}],
        },
    )
    db.add(brief)
    await db.flush()
    project.approved_brief_id = brief.id

    blocks: list[dict[str, Any]] = [
        {
            "type": "core/paragraph",
            "content": ("انتخاب کفش کوهنوردی مناسب با زیره ویبرام مهم‌ترین قدم برای صعود ایمن است."),
        },
        {"type": "core/heading", "level": 2, "content": "ویژگی‌های کفش کوهنوردی استاندارد"},
    ]
    article = Article(
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=site.id,
        brief_id=brief.id,
        version=1,
        status=article_status,
        ready_for_handoff=article_status == "approved",
        title="راهنمای خرید کفش کوهنوردی",
        slug="راهنمای-خرید-کفش-کوهنوردی",
        excerpt="چگونه کفش کوهنوردی بخریم؟",
        language="fa",
        blocks_json=blocks,
        serialized_html=serialize_gutenberg_blocks([]),
        word_count=20,
        cost_basis="unknown",
    )
    db.add(article)
    await db.flush()
    if article_status == "approved":
        project.approved_article_id = article.id
    await db.commit()
    return {
        "site_id": site.id,
        "project_id": project.id,
        "article_id": article.id,
        "det_page_id": det_page.id,
        "ai_page_id": ai_page.id,
    }


@pytest.mark.asyncio
async def test_cp03_ai_generation_hybrid_linking_and_approval_flow(
    api_client: AsyncClient, db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = "tenant-cp03-api-main"
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids = await _seed_seo_fixture(session, tenant_id)

    headers = {"X-Tenant-Id": tenant_id}
    await _enable_nine_router(api_client, headers)
    monkeypatch.setattr(
        ProviderRegistry,
        "build_adapter",
        lambda _self, _p: _MockSeoLLM("success", extra_page_id=ids["ai_page_id"]),
    )

    # 1. Generate SEO enrichment -> v1 draft with deterministic + pending AI links
    gen_res = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/generate",
        json={"include_ai_links": True},
        headers=headers,
    )
    assert gen_res.status_code == 201, gen_res.text
    v1 = gen_res.json()
    assert v1["version"] == 1
    assert v1["status"] == "draft"
    assert v1["ready_for_handoff"] is False
    assert v1["cost_basis"] == "measured"
    assert v1["measured_cost_usd"] == pytest.approx(0.012)
    assert v1["slug"] == "راهنمای-خرید-کفش-کوهنوردی"
    assert v1["structured_data"]["@context"] == "https://schema.org"
    assert v1["rank_math_payload"]["rank_math_focus_keyword"].startswith("کفش کوهنوردی")

    # Deterministic link auto-approved; hallucinated internal & untrusted external dropped
    int_origins = {
        (lnk["target_page_id"], lnk["origin"], lnk["approval_status"])
        for lnk in v1["internal_links"]
    }
    assert (ids["det_page_id"], "deterministic", "auto_approved") in int_origins
    assert (ids["ai_page_id"], "ai_suggested", "pending") in int_origins
    assert all(lnk["target_page_id"] != "pg_hallucinated_999" for lnk in v1["internal_links"])

    assert len(v1["external_links"]) == 1
    assert v1["external_links"][0]["domain"] == "who.int"
    assert v1["external_links"][0]["is_trusted_source"] is True
    assert v1["external_links"][0]["approval_status"] == "pending"

    # Pending links block validation_passed and submit
    assert v1["validation_passed"] is False
    sub_blocked = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/{v1['id']}/submit",
        headers=headers,
    )
    assert sub_blocked.status_code == 409

    # 2. Approve AI internal + external links -> creates immutable v2 draft
    ai_int_url = next(
        lnk["target_url"] for lnk in v1["internal_links"] if lnk["origin"] == "ai_suggested"
    )
    ext_url = v1["external_links"][0]["url"]
    dec_links_res = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/{v1['id']}/links/decide",
        json={
            "decisions": [
                {"link_type": "internal", "target_url": ai_int_url, "decision": "approved"},
                {"link_type": "external", "target_url": ext_url, "decision": "approved"},
            ]
        },
        headers=headers,
    )
    assert dec_links_res.status_code == 201
    v2 = dec_links_res.json()
    assert v2["version"] == 2
    assert v2["validation_passed"] is True
    assert v2["seo_score"] == 100

    # 3. Validate, submit, and approve v2 -> ready_for_handoff = True
    val_res = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/{v2['id']}/validate",
        headers=headers,
    )
    assert val_res.status_code == 200
    assert val_res.json()["passed"] is True

    sub_res = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/{v2['id']}/submit",
        headers=headers,
    )
    assert sub_res.status_code == 200
    assert sub_res.json()["status"] == "pending_approval"

    app_res = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/{v2['id']}/decide",
        json={"decision": "approved", "note": "تأیید نهایی سئو"},
        headers=headers,
    )
    assert app_res.status_code == 200
    assert app_res.json()["status"] == "approved"
    assert app_res.json()["ready_for_handoff"] is True

    # 4. PATCH v2 creates immutable v3 draft without mutating v2; approving v3 switches handoff
    patch_res = await api_client.patch(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/{v2['id']}",
        json={
            "seo_title": "راهنمای کامل خرید کفش کوهنوردی و صعود زمستانی",
            "meta_description": (
                "در این مقاله تخصصی تمام معیارهای خرید کفش کوهنوردی حرفه‌ای، "
                "انتخاب زیره ویبرام و نگهداری صحیح را بررسی می‌کنیم."
            ),
            "slug": "راهنمای-کامل-کفش-کوهنوردی",
            "focus_keyword": "کفش کوهنوردی",
            "secondary_keywords": ["صعود زمستانی"],
        },
        headers=headers,
    )
    assert patch_res.status_code == 200
    v3 = patch_res.json()
    assert v3["version"] == 3
    assert v3["status"] == "draft"
    assert v3["ready_for_handoff"] is False

    await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/{v3['id']}/submit",
        headers=headers,
    )
    app_v3 = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/{v3['id']}/decide",
        json={"decision": "approved"},
        headers=headers,
    )
    assert app_v3.status_code == 200
    assert app_v3.json()["ready_for_handoff"] is True

    list_res = await api_client.get(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo",
        headers=headers,
    )
    assert list_res.status_code == 200
    by_ver = {item["version"]: item for item in list_res.json()}
    assert by_ver[2]["ready_for_handoff"] is False
    assert by_ver[3]["ready_for_handoff"] is True

    async with factory() as session:
        proj = await session.get(ContentProject, ids["project_id"])
        assert proj is not None
        assert proj.approved_seo_enrichment_id == v3["id"]

    # 5. Dedicated internal & external link suggestion endpoints create new draft revisions
    sug_int = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/{v3['id']}/internal-links/suggest",
        json={"max_suggestions": 2},
        headers=headers,
    )
    assert sug_int.status_code == 201
    assert sug_int.json()["version"] == 4

    sug_ext = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/{v3['id']}/external-links/suggest",
        json={"max_suggestions": 2},
        headers=headers,
    )
    assert sug_ext.status_code == 201
    assert sug_ext.json()["version"] == 5


@pytest.mark.asyncio
async def test_cp03_trusted_sources_ai_failures_and_non_approved_article(
    api_client: AsyncClient, db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = "tenant-cp03-errors"
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids = await _seed_seo_fixture(session, tenant_id, article_status="draft")

    headers = {"X-Tenant-Id": tenant_id}
    await _enable_nine_router(api_client, headers)

    # 1. Non-approved article must be rejected (409)
    res_draft = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/generate",
        headers=headers,
    )
    assert res_draft.status_code == 409

    # Approve article directly in DB, then test malformed & timeout AI outputs
    async with factory() as session:
        art = await session.get(Article, ids["article_id"])
        assert art is not None
        art.status = "approved"
        art.ready_for_handoff = True
        await session.commit()

    for mode, expected_codes in (("malformed", (502,)), ("timeout", (502, 503))):
        monkeypatch.setattr(
            ProviderRegistry, "build_adapter", lambda _self, _p, m=mode: _MockSeoLLM(m)
        )
        res_err = await api_client.post(
            f"/api/v1/projects/{ids['project_id']}/articles/{ids['article_id']}/seo/generate",
            headers=headers,
        )
        assert res_err.status_code in expected_codes

    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(ArticleSeoEnrichment).where(
                        ArticleSeoEnrichment.tenant_id == tenant_id,
                        ArticleSeoEnrichment.article_id == ids["article_id"],
                    )
                )
            )
            .scalars()
            .all()
        )
        assert rows == []

    # 2. Trusted external sources CRUD
    add_src = await api_client.post(
        f"/api/v1/sites/{ids['site_id']}/trusted-sources",
        json={"domain": "https://www.mohme.gov.ir", "label": "وزارت بهداشت", "category": "gov"},
        headers=headers,
    )
    assert add_src.status_code == 201
    src_id = add_src.json()["id"]
    assert add_src.json()["domain"] == "mohme.gov.ir"

    list_src = await api_client.get(
        f"/api/v1/sites/{ids['site_id']}/trusted-sources", headers=headers
    )
    assert list_src.status_code == 200
    assert any(s["id"] == src_id for s in list_src.json())

    del_src = await api_client.delete(
        f"/api/v1/sites/{ids['site_id']}/trusted-sources/{src_id}", headers=headers
    )
    assert del_src.status_code == 204


@pytest.mark.asyncio
async def test_cp03_tenant_isolation_and_rbac(
    api_client: AsyncClient, db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids_a = await _seed_seo_fixture(session, "tenant-cp03-iso-a")
        await _seed_seo_fixture(session, "tenant-cp03-iso-b")

    headers_a = {"X-Tenant-Id": "tenant-cp03-iso-a"}
    headers_b = {"X-Tenant-Id": "tenant-cp03-iso-b"}
    await _enable_nine_router(api_client, headers_a)
    monkeypatch.setattr(
        ProviderRegistry,
        "build_adapter",
        lambda _self, _p: _MockSeoLLM("success", extra_page_id=ids_a["ai_page_id"]),
    )

    gen_a = await api_client.post(
        f"/api/v1/projects/{ids_a['project_id']}/articles/{ids_a['article_id']}/seo/generate",
        json={"include_ai_links": False},
        headers=headers_a,
    )
    assert gen_a.status_code == 201
    seo_id = gen_a.json()["id"]

    # Cross-tenant access must return 404
    assert (
        await api_client.get(
            f"/api/v1/projects/{ids_a['project_id']}/articles/{ids_a['article_id']}/seo",
            headers=headers_b,
        )
    ).status_code == 404
    assert (
        await api_client.post(
            f"/api/v1/projects/{ids_a['project_id']}/articles/{ids_a['article_id']}/seo/generate",
            headers=headers_b,
        )
    ).status_code == 404
    assert (
        await api_client.get(
            f"/api/v1/sites/{ids_a['site_id']}/trusted-sources",
            headers=headers_b,
        )
    ).status_code == 404

    # Viewer role: reads & validate allowed (200), mutations forbidden (403)
    app = api_client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        tenant_id="tenant-cp03-iso-a", actor="viewer-1", role="viewer"
    )
    try:
        assert (
            await api_client.get(
                f"/api/v1/projects/{ids_a['project_id']}/articles/{ids_a['article_id']}/seo"
            )
        ).status_code == 200
        assert (
            await api_client.post(
                f"/api/v1/projects/{ids_a['project_id']}/articles/{ids_a['article_id']}/seo/{seo_id}/validate"
            )
        ).status_code == 200
        assert (
            await api_client.post(
                f"/api/v1/projects/{ids_a['project_id']}/articles/{ids_a['article_id']}/seo/generate"
            )
        ).status_code == 403
        assert (
            await api_client.post(
                f"/api/v1/projects/{ids_a['project_id']}/articles/{ids_a['article_id']}/seo/{seo_id}/submit"
            )
        ).status_code == 403
        assert (
            await api_client.post(
                f"/api/v1/sites/{ids_a['site_id']}/trusted-sources",
                json={"domain": "example.org", "label": "Ex"},
            )
        ).status_code == 403
    finally:
        app.dependency_overrides.pop(get_tenant_context, None)


@pytest.mark.asyncio
async def test_cp03_site_scoped_trusted_source_delete_and_internal_link_validation(
    api_client: AsyncClient, db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = "tenant-cp03-reg"
    other_tenant = "tenant-cp03-reg-other"
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids_1 = await _seed_seo_fixture(session, tenant_id)
        site_repo = SiteRepository(CredentialVault())
        site_2 = await site_repo.create_site(
            session, tenant_id=tenant_id, name="Site Two", domain="site2.example"
        )
        site_2_page = ContentPage(
            tenant_id=tenant_id,
            site_id=site_2.id,
            external_id="201",
            content_type="post",
            wp_status="publish",
            url="https://site2.example/other-site-page",
            slug="other-site-page",
            title="صفحه سایت دوم",
            focus_keyword="سایت دوم",
            rankmath_source="none",
        )
        global_src = TrustedExternalSource(
            tenant_id=tenant_id,
            site_id=None,
            domain="iso.org",
            label="ISO Global",
            category="standards",
            language="en",
        )
        session.add_all([site_2_page, global_src])
        await session.commit()
        site_2_id = site_2.id
        site_2_page_id = site_2_page.id
        global_src_id = global_src.id

    headers = {"X-Tenant-Id": tenant_id}
    other_headers = {"X-Tenant-Id": other_tenant}
    await _enable_nine_router(api_client, headers)
    monkeypatch.setattr(
        ProviderRegistry,
        "build_adapter",
        lambda _self, _p: _MockSeoLLM("success", extra_page_id=ids_1["ai_page_id"]),
    )

    # 1. Site-scoped trusted-source deletion
    src_res = await api_client.post(
        f"/api/v1/sites/{ids_1['site_id']}/trusted-sources",
        json={"domain": "nih.gov", "label": "NIH"},
        headers=headers,
    )
    assert src_res.status_code == 201
    src_id = src_res.json()["id"]

    # Wrong site in same tenant -> 404
    assert (
        await api_client.delete(
            f"/api/v1/sites/{site_2_id}/trusted-sources/{src_id}",
            headers=headers,
        )
    ).status_code == 404

    # Tenant-global source (site_id IS NULL) cannot be deleted via site-specific endpoint -> 404
    assert (
        await api_client.delete(
            f"/api/v1/sites/{ids_1['site_id']}/trusted-sources/{global_src_id}",
            headers=headers,
        )
    ).status_code == 404

    # Cross-tenant delete -> 404
    assert (
        await api_client.delete(
            f"/api/v1/sites/{ids_1['site_id']}/trusted-sources/{src_id}",
            headers=other_headers,
        )
    ).status_code == 404

    # Correct site in same tenant -> 204
    assert (
        await api_client.delete(
            f"/api/v1/sites/{ids_1['site_id']}/trusted-sources/{src_id}",
            headers=headers,
        )
    ).status_code == 204

    # 2. User-supplied internal links validation in PATCH
    gen_res = await api_client.post(
        f"/api/v1/projects/{ids_1['project_id']}/articles/{ids_1['article_id']}/seo/generate",
        json={"include_ai_links": False},
        headers=headers,
    )
    assert gen_res.status_code == 201
    seo_id = gen_res.json()["id"]
    base_patch = {
        "seo_title": "راهنمای جامع خرید کفش کوهنوردی حرفه‌ای و ضدآب",
        "meta_description": (
            "در این راهنمای جامع با نکات مهم انتخاب و خرید کفش کوهنوردی مناسب "
            "و بررسی زیره ویبرام آشنا شوید."
        ),
        "slug": "راهنمای-خرید-کفش-کوهنوردی",
        "focus_keyword": "کفش کوهنوردی",
    }

    # Unknown page ID -> 409
    bad_unknown = await api_client.patch(
        f"/api/v1/projects/{ids_1['project_id']}/articles/{ids_1['article_id']}/seo/{seo_id}",
        json={
            **base_patch,
            "internal_links": [
                {
                    "target_page_id": "pg_missing",
                    "target_url": f"https://{tenant_id}.example/backpack-guide",
                    "target_title": "جعلی",
                    "anchor_text": "کوله",
                    "origin": "manual",
                    "approval_status": "approved",
                }
            ],
        },
        headers=headers,
    )
    assert bad_unknown.status_code == 409

    # Cross-site page ID (same tenant) -> 409
    bad_cross_site = await api_client.patch(
        f"/api/v1/projects/{ids_1['project_id']}/articles/{ids_1['article_id']}/seo/{seo_id}",
        json={
            **base_patch,
            "internal_links": [
                {
                    "target_page_id": site_2_page_id,
                    "target_url": "https://site2.example/other-site-page",
                    "target_title": "صفحه سایت دوم",
                    "anchor_text": "سایت دوم",
                    "origin": "manual",
                    "approval_status": "approved",
                }
            ],
        },
        headers=headers,
    )
    assert bad_cross_site.status_code == 409

    # URL/page-ID mismatch -> 409
    bad_mismatch = await api_client.patch(
        f"/api/v1/projects/{ids_1['project_id']}/articles/{ids_1['article_id']}/seo/{seo_id}",
        json={
            **base_patch,
            "internal_links": [
                {
                    "target_page_id": ids_1["ai_page_id"],
                    "target_url": "https://evil.example/phish",
                    "target_title": "جعلی",
                    "anchor_text": "کوله پشتی",
                    "origin": "manual",
                    "approval_status": "approved",
                }
            ],
        },
        headers=headers,
    )
    assert bad_mismatch.status_code == 409

    # Valid same-site manual internal link -> 200
    good_patch = await api_client.patch(
        f"/api/v1/projects/{ids_1['project_id']}/articles/{ids_1['article_id']}/seo/{seo_id}",
        json={
            **base_patch,
            "internal_links": [
                {
                    "target_page_id": ids_1["ai_page_id"],
                    "target_url": f"https://{tenant_id}.example/backpack-guide",
                    "target_title": "عنوان دلخواه",
                    "anchor_text": "راهنمای کوله پشتی",
                    "origin": "manual",
                    "approval_status": "pending",
                }
            ],
        },
        headers=headers,
    )
    assert good_patch.status_code == 200
    saved_links = good_patch.json()["internal_links"]
    assert len(saved_links) == 1
    assert saved_links[0]["target_page_id"] == ids_1["ai_page_id"]
    assert saved_links[0]["target_title"] == "راهنمای انتخاب کوله پشتی کوهنوردی"
    assert saved_links[0]["approval_status"] == "approved"
