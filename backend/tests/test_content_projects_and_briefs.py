"""Backend tests for CP-01 Content Projects & AI Content Briefs."""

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
from icpe.db.ai_models import AIUsageRecord
from icpe.db.models import ContentBrief
from icpe.repositories import KeywordRepository, SiteRepository
from icpe.security import CredentialVault, TenantContext, get_tenant_context


def _valid_brief_payload(title: str = "راهنمای خرید کفش کوهنوردی") -> dict[str, Any]:
    return {
        "search_goal": "آموزش انتخاب و خرید کفش کوهنوردی مناسب",
        "search_intent": "commercial",
        "target_audience": "کوهنوردان مبتدی و نیمه‌حرفه‌ای",
        "language": "fa",
        "suggested_title": title,
        "seo_title": f"{title} | راهنمای کامل",
        "meta_description": "نکات مهم خرید کفش کوهنوردی ضدآب و سبک.",
        "outline": [
            {"level": "h2", "heading": "انواع کفش کوهنوردی", "notes": "مقایسه مدل‌ها"},
            {"level": "h3", "heading": "کفش ترکینگ در برابر بک‌پکینگ", "notes": ""},
        ],
        "questions_to_answer": ["چگونه سایز مناسب کفش کوهنوردی را انتخاب کنیم؟"],
        "entities_and_terms": ["زیره ویبرام", "گورتکس", "کوهنوردی"],
        "internal_link_candidates": [
            {"title": "کوله پشتی کوهنوردی", "url": "/backpack", "anchor_hint": "کوله پشتی"}
        ],
        "sources_and_references": ["https://example.com/mountaineering-guide"],
        "tone_and_style": "آموزشی، دقیق و قابل اعتماد",
        "suggested_word_count": 1800,
    }


class _MockBriefLLM:
    vendor = "nine_router"

    def __init__(self, mode: str = "success") -> None:
        self._mode = mode

    def declared_capabilities(self) -> list[ProviderCapabilityDecl]:
        return [
            ProviderCapabilityDecl(
                capability=AICapabilityType.STRUCTURED_EXTRACTION,
                input_formats=("text", "json"),
                output_formats=("json",),
            )
        ]

    async def health_check(self, model_key: str | None = None) -> ProviderHealthResult:
        return ProviderHealthResult(ok=True, status="healthy", message="ok", latency_ms=10)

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
            raise AIProviderError("Request timed out", code="timeout", retryable=False)
        if self._mode == "malformed":
            return LLMTextResponse(
                text="{not-valid-json",
                parsed_json=None,
                model_used=model_key,
                usage=TokenUsage(input_tokens=50, output_tokens=20),
            )
        if self._mode == "no_usage":
            payload = _valid_brief_payload("بریف بدون هزینه ثبت‌شده")
            return LLMTextResponse(
                text=json.dumps(payload, ensure_ascii=False),
                parsed_json=payload,
                model_used=model_key,
                usage=TokenUsage(),
            )
        payload = _valid_brief_payload()
        return LLMTextResponse(
            text=json.dumps(payload, ensure_ascii=False),
            parsed_json=payload,
            model_used=model_key,
            usage=TokenUsage(input_tokens=420, output_tokens=680, measured_cost_usd=0.0125),
        )


async def _seed_site_and_keywords(db: AsyncSession, tenant_id: str) -> dict[str, str]:
    vault = CredentialVault()
    site_repo = SiteRepository(vault)
    kw_repo = KeywordRepository()
    site = await site_repo.create_site(
        db, tenant_id=tenant_id, name="CP01 Site", domain="cp01.example"
    )
    kw1, _ = await kw_repo.upsert_keyword(
        db, tenant_id=tenant_id, site_id=site.id, keyword_text="کفش کوهنوردی"
    )
    kw2, _ = await kw_repo.upsert_keyword(
        db, tenant_id=tenant_id, site_id=site.id, keyword_text="بهترین کفش کوهنوردی"
    )
    await db.commit()
    return {"site_id": site.id, "kw1_id": kw1.id, "kw2_id": kw2.id}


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


@pytest.mark.asyncio
async def test_cp01_project_brief_edit_approval_and_cost_tracking(
    api_client: AsyncClient, db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = "tenant-cp01"
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids = await _seed_site_and_keywords(session, tenant_id)

    headers = {"X-Tenant-Id": tenant_id}
    await _enable_nine_router(api_client, headers)
    monkeypatch.setattr(
        ProviderRegistry, "build_adapter", lambda _self, _p: _MockBriefLLM("success")
    )

    # 1. Create project
    create_res = await api_client.post(
        "/api/v1/projects",
        json={
            "site_id": ids["site_id"],
            "title": "پروژه کفش کوهنوردی",
            "language": "fa",
            "keyword_ids": [ids["kw1_id"], ids["kw2_id"]],
            "primary_keyword_id": ids["kw1_id"],
        },
        headers=headers,
    )
    assert create_res.status_code == 201
    proj = create_res.json()
    project_id = proj["id"]
    assert proj["status"] == "draft"
    assert len(proj["keywords"]) == 2
    assert proj["keywords"][0]["role"] == "primary"

    # 2. Generate brief via TaskRouter + 9Router mock
    gen_res = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/generate", headers=headers
    )
    assert gen_res.status_code == 201, gen_res.text
    brief = gen_res.json()
    brief_id = brief["id"]
    assert brief["version"] == 1
    assert brief["status"] == "draft"
    assert brief["eligible_for_production"] is False
    assert brief["input_tokens"] == 420
    assert brief["output_tokens"] == 680
    assert brief["measured_cost_usd"] == 0.0125
    assert brief["cost_basis"] == "measured"

    # Verify AIUsageRecord persisted
    async with factory() as session:
        usage_rows = (
            (
                await session.execute(
                    select(AIUsageRecord).where(
                        AIUsageRecord.tenant_id == tenant_id,
                        AIUsageRecord.correlation_id == brief["ai_correlation_id"],
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(usage_rows) == 1

    # 3. Cannot approve/reject before submitting
    premature_decide = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{brief_id}/decide",
        json={"decision": "approved"},
        headers=headers,
    )
    assert premature_decide.status_code == 409

    # 4. Edit & persist brief (increments version)
    edited_payload = _valid_brief_payload("عنوان ویرایش‌شده کفش کوهنوردی")
    patch_res = await api_client.patch(
        f"/api/v1/projects/{project_id}/briefs/{brief_id}",
        json={"brief": edited_payload},
        headers=headers,
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["version"] == 2
    assert patch_res.json()["brief"]["suggested_title"] == "عنوان ویرایش‌شده کفش کوهنوردی"
    assert patch_res.json()["eligible_for_production"] is False

    # 5. Submit & Approve
    sub_res = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{brief_id}/submit", headers=headers
    )
    assert sub_res.status_code == 200
    assert sub_res.json()["status"] == "pending_approval"

    app_res = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{brief_id}/decide",
        json={"decision": "approved", "note": "تأیید نهایی برای CP-02"},
        headers=headers,
    )
    assert app_res.status_code == 200
    assert app_res.json()["status"] == "approved"
    assert app_res.json()["eligible_for_production"] is True

    detail_res = await api_client.get(f"/api/v1/projects/{project_id}", headers=headers)
    assert detail_res.status_code == 200
    assert detail_res.json()["status"] == "approved"
    assert detail_res.json()["approved_brief_id"] == brief_id

    # 6. Unavailable usage/cost is preserved as unknown (never fabricated)
    monkeypatch.setattr(
        ProviderRegistry, "build_adapter", lambda _self, _p: _MockBriefLLM("no_usage")
    )
    gen2 = await api_client.post(f"/api/v1/projects/{project_id}/briefs/generate", headers=headers)
    assert gen2.status_code == 201
    b2 = gen2.json()
    assert b2["version"] == 3
    assert b2["input_tokens"] is None
    assert b2["measured_cost_usd"] is None
    assert b2["estimated_cost_usd"] is None
    assert b2["cost_basis"] == "unknown"

    # Submit & Reject b2
    await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{b2['id']}/submit", headers=headers
    )
    rej_res = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{b2['id']}/decide",
        json={"decision": "rejected", "note": "نیاز به بازبینی"},
        headers=headers,
    )
    assert rej_res.status_code == 200
    assert rej_res.json()["status"] == "rejected"
    assert rej_res.json()["eligible_for_production"] is False


@pytest.mark.asyncio
async def test_cp01_ai_failures_do_not_persist_brief_and_enforce_isolation_rbac(
    api_client: AsyncClient, db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_a = "tenant-cp01-a"
    tenant_b = "tenant-cp01-b"
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids_a = await _seed_site_and_keywords(session, tenant_a)
        ids_b = await _seed_site_and_keywords(session, tenant_b)

    # Cross-tenant keyword rejection on project creation
    bad_create = await api_client.post(
        "/api/v1/projects",
        json={
            "site_id": ids_a["site_id"],
            "title": "Cross tenant attempt",
            "keyword_ids": [ids_b["kw1_id"]],
        },
        headers={"X-Tenant-Id": tenant_a},
    )
    assert bad_create.status_code == 404

    ok_create = await api_client.post(
        "/api/v1/projects",
        json={
            "site_id": ids_a["site_id"],
            "title": "پروژه ایزوله",
            "keyword_ids": [ids_a["kw1_id"]],
        },
        headers={"X-Tenant-Id": tenant_a},
    )
    assert ok_create.status_code == 201
    project_id = ok_create.json()["id"]

    # AI timeout -> 502 and no ContentBrief persisted
    await _enable_nine_router(api_client, {"X-Tenant-Id": tenant_a})
    monkeypatch.setattr(
        ProviderRegistry, "build_adapter", lambda _self, _p: _MockBriefLLM("timeout")
    )
    timeout_res = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/generate",
        headers={"X-Tenant-Id": tenant_a},
    )
    assert timeout_res.status_code in (502, 503)

    # Malformed AI JSON -> 502 and no ContentBrief persisted
    monkeypatch.setattr(
        ProviderRegistry, "build_adapter", lambda _self, _p: _MockBriefLLM("malformed")
    )
    mal_res = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/generate",
        headers={"X-Tenant-Id": tenant_a},
    )
    assert mal_res.status_code == 502

    async with factory() as session:
        briefs = (
            (
                await session.execute(
                    select(ContentBrief).where(ContentBrief.project_id == project_id)
                )
            )
            .scalars()
            .all()
        )
        assert briefs == []

    # Cross-tenant GET project -> 404
    assert (
        await api_client.get(f"/api/v1/projects/{project_id}", headers={"X-Tenant-Id": tenant_b})
    ).status_code == 404

    # RBAC: viewer can read, cannot create/generate
    app = api_client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        tenant_id=tenant_a, actor="viewer-1", role="viewer", user_id="viewer-1"
    )
    try:
        assert (await api_client.get(f"/api/v1/projects/{project_id}")).status_code == 200
        assert (
            await api_client.post(
                "/api/v1/projects",
                json={
                    "site_id": ids_a["site_id"],
                    "title": "Blocked",
                    "keyword_ids": [ids_a["kw1_id"]],
                },
            )
        ).status_code == 403
        assert (
            await api_client.post(f"/api/v1/projects/{project_id}/briefs/generate")
        ).status_code == 403
    finally:
        app.dependency_overrides.pop(get_tenant_context, None)
