"""Backend tests for CP-01 Content Projects & AI Content Briefs."""

from __future__ import annotations

import json
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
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
from icpe.db.models import ContentBrief, ContentProject, ContentProjectKeyword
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

    # 4. Edit & persist brief -> creates immutable v2, leaving v1 unchanged
    edited_payload = _valid_brief_payload("عنوان ویرایش‌شده کفش کوهنوردی")
    patch_res = await api_client.patch(
        f"/api/v1/projects/{project_id}/briefs/{brief_id}",
        json={"brief": edited_payload},
        headers=headers,
    )
    assert patch_res.status_code == 200
    v2 = patch_res.json()
    v2_id = v2["id"]
    assert v2_id != brief_id
    assert v2["version"] == 2
    assert v2["status"] == "draft"
    assert v2["brief"]["suggested_title"] == "عنوان ویرایش‌شده کفش کوهنوردی"
    assert v2["eligible_for_production"] is False
    assert v2["cost_basis"] == "unknown"

    # Verify v1 remains completely untouched
    async with factory() as session:
        v1_row = await session.get(ContentBrief, brief_id)
        assert v1_row is not None
        assert v1_row.version == 1
        assert v1_row.brief_json["suggested_title"] == "راهنمای خرید کفش کوهنوردی"

    # 5. Submit & Approve v2 -> v2 becomes approved & eligible
    sub_res = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{v2_id}/submit", headers=headers
    )
    assert sub_res.status_code == 200
    assert sub_res.json()["status"] == "pending_approval"

    app_res = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{v2_id}/decide",
        json={"decision": "approved", "note": "تأیید نهایی برای CP-02"},
        headers=headers,
    )
    assert app_res.status_code == 200
    assert app_res.json()["status"] == "approved"
    assert app_res.json()["eligible_for_production"] is True

    detail_res = await api_client.get(f"/api/v1/projects/{project_id}", headers=headers)
    assert detail_res.status_code == 200
    assert detail_res.json()["status"] == "approved"
    assert detail_res.json()["approved_brief_id"] == v2_id
    assert len(detail_res.json()["briefs"]) == 2

    # 5b. Editing an approved brief creates v3 (not eligible), preserving v2's approval & audit
    v3_payload = _valid_brief_payload("نسخه سوم پس از تأیید")
    v3_res = await api_client.patch(
        f"/api/v1/projects/{project_id}/briefs/{v2_id}",
        json={"brief": v3_payload},
        headers=headers,
    )
    assert v3_res.status_code == 200
    v3 = v3_res.json()
    assert v3["version"] == 3
    assert v3["status"] == "draft"
    assert v3["eligible_for_production"] is False

    # v2 still retains its historical approval & audit trail
    async with factory() as session:
        v2_row = await session.get(ContentBrief, v2_id)
        assert v2_row is not None
        assert v2_row.status == "approved"
        assert v2_row.decision_note == "تأیید نهایی برای CP-02"
        assert v2_row.reviewed_by is not None
        assert v2_row.eligible_for_production is True

    # Approving v3 makes ONLY v3 eligible while keeping v2's historical approved status
    await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{v3['id']}/submit", headers=headers
    )
    v3_app = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{v3['id']}/decide",
        json={"decision": "approved", "note": "تأیید نسخه ۳"},
        headers=headers,
    )
    assert v3_app.status_code == 200
    assert v3_app.json()["eligible_for_production"] is True

    async with factory() as session:
        v2_after = await session.get(ContentBrief, v2_id)
        v3_after = await session.get(ContentBrief, v3["id"])
        proj_after = await session.get(ContentProject, project_id)
        assert v2_after is not None and v3_after is not None and proj_after is not None
        assert v2_after.status == "approved"
        assert v2_after.decision_note == "تأیید نهایی برای CP-02"
        assert v2_after.eligible_for_production is False
        assert v3_after.eligible_for_production is True
        assert proj_after.approved_brief_id == v3["id"]

    # 6. Unavailable usage/cost is preserved as unknown (never fabricated)
    monkeypatch.setattr(
        ProviderRegistry, "build_adapter", lambda _self, _p: _MockBriefLLM("no_usage")
    )
    gen2 = await api_client.post(f"/api/v1/projects/{project_id}/briefs/generate", headers=headers)
    assert gen2.status_code == 201
    b4 = gen2.json()
    assert b4["version"] == 4
    assert b4["input_tokens"] is None
    assert b4["measured_cost_usd"] is None
    assert b4["estimated_cost_usd"] is None
    assert b4["cost_basis"] == "unknown"

    # Submit & Reject b4
    await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{b4['id']}/submit", headers=headers
    )
    rej_res = await api_client.post(
        f"/api/v1/projects/{project_id}/briefs/{b4['id']}/decide",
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


@pytest.mark.asyncio
async def test_cp01_database_composite_fk_rejects_cross_tenant_and_cross_site(
    db_engine: AsyncEngine,
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids_a = await _seed_site_and_keywords(session, "tenant-fk-a")
        ids_b = await _seed_site_and_keywords(session, "tenant-fk-b")

        site_repo = SiteRepository(CredentialVault())
        kw_repo = KeywordRepository()
        site_a2 = await site_repo.create_site(
            session, tenant_id="tenant-fk-a", name="Site A2", domain="a2.example"
        )
        kw_a2, _ = await kw_repo.upsert_keyword(
            session, tenant_id="tenant-fk-a", site_id=site_a2.id, keyword_text="کلمه دوم"
        )

        proj_a = ContentProject(
            tenant_id="tenant-fk-a",
            site_id=ids_a["site_id"],
            title="Valid Project A",
            status="draft",
            language="fa",
        )
        proj_b = ContentProject(
            tenant_id="tenant-fk-b",
            site_id=ids_b["site_id"],
            title="Valid Project B",
            status="draft",
            language="fa",
        )
        session.add_all([proj_a, proj_b])
        await session.flush()

        brief_b = ContentBrief(
            tenant_id="tenant-fk-b",
            project_id=proj_b.id,
            site_id=ids_b["site_id"],
            version=1,
            status="approved",
            eligible_for_production=True,
            brief_json=_valid_brief_payload(),
        )
        session.add(brief_b)
        await session.commit()

        # 1. Cross-tenant ContentProject -> Site rejected by fk_content_projects_site_tenant
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                session.add(
                    ContentProject(
                        tenant_id="tenant-fk-a",
                        site_id=ids_b["site_id"],
                        title="Bad Cross-Tenant Site",
                        status="draft",
                        language="fa",
                    )
                )
                await session.flush()

        # 2. Cross-site ContentProjectKeyword rejected by fk_cpk_keyword_tenant_site
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                session.add(
                    ContentProjectKeyword(
                        tenant_id="tenant-fk-a",
                        project_id=proj_a.id,
                        site_id=ids_a["site_id"],
                        keyword_id=kw_a2.id,
                        role="secondary",
                    )
                )
                await session.flush()

        # 3. Cross-tenant ContentProjectKeyword rejected by fk_cpk_keyword_tenant_site
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                session.add(
                    ContentProjectKeyword(
                        tenant_id="tenant-fk-a",
                        project_id=proj_a.id,
                        site_id=ids_a["site_id"],
                        keyword_id=ids_b["kw1_id"],
                        role="secondary",
                    )
                )
                await session.flush()

        # 4. Cross-site ContentBrief rejected by fk_content_briefs_project_tenant_site
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                session.add(
                    ContentBrief(
                        tenant_id="tenant-fk-a",
                        project_id=proj_a.id,
                        site_id=site_a2.id,
                        version=1,
                        status="draft",
                        eligible_for_production=False,
                        brief_json=_valid_brief_payload(),
                    )
                )
                await session.flush()

        # 5. Cross-tenant approved_brief_id rejected by fk_content_projects_approved_brief
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                proj_a.approved_brief_id = brief_b.id
                await session.flush()
        await session.rollback()
