"""Backend tests for CP-02 Article Generation & Immutable Article Revisions."""

from __future__ import annotations

import asyncio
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
from icpe.ai.router import TaskRouter
from icpe.db.ai_models import AIUsageRecord
from icpe.db.models import Article, ContentBrief, ContentProject
from icpe.repositories import (
    ArticleRepository,
    ContentProjectRepository,
    KeywordRepository,
    SiteRepository,
    ValidationConflictError,
)
from icpe.schemas.articles import ArticleUpdateRequest, HeadingBlock, ParagraphBlock
from icpe.security import CredentialVault, TenantContext, get_tenant_context
from icpe.services.article_service import ArticleService
from icpe.services.gutenberg import compute_word_count, serialize_gutenberg_blocks


def _valid_brief_payload(title: str = "راهنمای خرید کفش کوهنوردی") -> dict[str, Any]:
    return {
        "search_goal": "آموزش انتخاب کفش کوهنوردی",
        "search_intent": "commercial",
        "target_audience": "کوهنوردان",
        "language": "fa",
        "suggested_title": title,
        "seo_title": f"{title} | راهنمای کامل",
        "meta_description": "نکات مهم خرید کفش کوهنوردی.",
        "outline": [{"level": "h2", "heading": "انواع کفش", "notes": ""}],
        "questions_to_answer": ["چگونه سایز مناسب انتخاب کنیم؟"],
        "entities_and_terms": ["ویبرام", "گورتکس"],
        "internal_link_candidates": [],
        "sources_and_references": [],
        "tone_and_style": "آموزشی و دقیق",
        "suggested_word_count": 1500,
    }


def _valid_article_payload(title: str = "راهنمای کامل خرید کفش کوهنوردی") -> dict[str, Any]:
    return {
        "title": title,
        "excerpt": "در این مقاله بهترین روش انتخاب کفش کوهنوردی را بررسی می‌کنیم.",
        "blocks": [
            {"type": "core/heading", "level": 2, "content": "انواع کفش کوهنوردی"},
            {
                "type": "core/paragraph",
                "content": "انتخاب کفش مناسب نقش مهمی در ایمنی و راحتی کوهنوردی دارد.",
            },
            {
                "type": "core/list",
                "ordered": False,
                "items": ["کفش ترکینگ سبک", "کفش بک‌پکینگ سنگین"],
            },
            {"type": "core/separator", "style": "default"},
        ],
    }


class _MockArticleLLM:
    vendor = "9router"

    def __init__(self, mode: str = "success") -> None:
        self._mode = mode

    def declared_capabilities(self) -> list[ProviderCapabilityDecl]:
        return [
            ProviderCapabilityDecl(
                capability=AICapabilityType.TEXT_GENERATION,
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
                text="{invalid-json",
                parsed_json=None,
                model_used=model_key,
                usage=TokenUsage(input_tokens=40, output_tokens=10),
            )
        if self._mode == "no_usage":
            payload = _valid_article_payload("مقاله بدون هزینه ثبت‌شده")
            return LLMTextResponse(
                text=json.dumps(payload, ensure_ascii=False),
                parsed_json=payload,
                model_used=model_key,
                usage=TokenUsage(),
            )
        payload = _valid_article_payload()
        return LLMTextResponse(
            text=json.dumps(payload, ensure_ascii=False),
            parsed_json=payload,
            model_used=model_key,
            usage=TokenUsage(input_tokens=850, output_tokens=1200, measured_cost_usd=0.032),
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


async def _seed_project(
    db: AsyncSession, tenant_id: str, *, approve_brief: bool = True
) -> dict[str, str]:
    vault = CredentialVault()
    site_repo = SiteRepository(vault)
    kw_repo = KeywordRepository()
    site = await site_repo.create_site(
        db, tenant_id=tenant_id, name="CP02 Site", domain=f"{tenant_id}.example"
    )
    kw, _ = await kw_repo.upsert_keyword(
        db, tenant_id=tenant_id, site_id=site.id, keyword_text="کفش کوهنوردی"
    )
    project = ContentProject(
        tenant_id=tenant_id,
        site_id=site.id,
        title="پروژه مقاله کفش کوهنوردی",
        status="approved" if approve_brief else "draft",
        language="fa",
    )
    db.add(project)
    await db.flush()

    brief = ContentBrief(
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=site.id,
        version=1,
        status="approved" if approve_brief else "draft",
        eligible_for_production=approve_brief,
        brief_json=_valid_brief_payload(),
    )
    db.add(brief)
    await db.flush()
    if approve_brief:
        project.approved_brief_id = brief.id
    await db.commit()
    return {
        "site_id": site.id,
        "kw_id": kw.id,
        "project_id": project.id,
        "brief_id": brief.id,
    }


def test_gutenberg_serializer_is_deterministic_and_escapes_html() -> None:
    blocks = [
        HeadingBlock(level=2, content="عنوان <script>alert(1)</script>"),
        ParagraphBlock(content="متن نمونه با دو جمله."),
    ]
    out1 = serialize_gutenberg_blocks(blocks)
    out2 = serialize_gutenberg_blocks(blocks)
    assert out1 == out2
    assert '<!-- wp:heading {"level":2} -->' in out1
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out1
    assert "<script>" not in out1
    assert compute_word_count(blocks) == 7


@pytest.mark.asyncio
async def test_cp02_rejects_non_approved_brief_and_malformed_output(
    api_client: AsyncClient, db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = "tenant-cp02-gate"
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids_unapproved = await _seed_project(session, tenant_id, approve_brief=False)

    headers = {"X-Tenant-Id": tenant_id}
    await _enable_nine_router(api_client, headers)

    # 1. Must reject generation when project has no approved brief
    res_unapproved = await api_client.post(
        f"/api/v1/projects/{ids_unapproved['project_id']}/articles/generate",
        headers=headers,
    )
    assert res_unapproved.status_code == 409

    # 2. Approve brief directly in DB, test malformed & timeout AI responses
    async with factory() as session:
        proj = await session.get(ContentProject, ids_unapproved["project_id"])
        brf = await session.get(ContentBrief, ids_unapproved["brief_id"])
        assert proj is not None and brf is not None
        brf.status = "approved"
        brf.eligible_for_production = True
        proj.approved_brief_id = brf.id
        await session.commit()

    monkeypatch.setattr(
        ProviderRegistry, "build_adapter", lambda _self, _p: _MockArticleLLM("malformed")
    )
    res_mal = await api_client.post(
        f"/api/v1/projects/{ids_unapproved['project_id']}/articles/generate",
        headers=headers,
    )
    assert res_mal.status_code == 502

    monkeypatch.setattr(
        ProviderRegistry, "build_adapter", lambda _self, _p: _MockArticleLLM("timeout")
    )
    res_to = await api_client.post(
        f"/api/v1/projects/{ids_unapproved['project_id']}/articles/generate",
        headers=headers,
    )
    assert res_to.status_code in (502, 503)

    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(Article).where(Article.project_id == ids_unapproved["project_id"])
                )
            )
            .scalars()
            .all()
        )
        assert rows == []


@pytest.mark.asyncio
async def test_cp02_article_generation_immutable_revisions_approval_and_cost(
    api_client: AsyncClient, db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = "tenant-cp02-flow"
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids = await _seed_project(session, tenant_id, approve_brief=True)

    headers = {"X-Tenant-Id": tenant_id}
    await _enable_nine_router(api_client, headers)
    monkeypatch.setattr(
        ProviderRegistry, "build_adapter", lambda _self, _p: _MockArticleLLM("success")
    )

    project_id = ids["project_id"]

    # 1. Generate v1 from approved brief
    gen_res = await api_client.post(
        f"/api/v1/projects/{project_id}/articles/generate", headers=headers
    )
    assert gen_res.status_code == 201
    v1 = gen_res.json()
    assert v1["version"] == 1
    assert v1["brief_id"] == ids["brief_id"]
    assert v1["status"] == "draft"
    assert v1["ready_for_handoff"] is False
    assert v1["input_tokens"] == 850
    assert v1["output_tokens"] == 1200
    assert v1["measured_cost_usd"] == 0.032
    assert v1["cost_basis"] == "measured"
    assert "<!-- wp:heading" in v1["serialized_html"]

    async with factory() as session:
        usage_rows = (
            (
                await session.execute(
                    select(AIUsageRecord).where(
                        AIUsageRecord.tenant_id == tenant_id,
                        AIUsageRecord.correlation_id == v1["ai_correlation_id"],
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(usage_rows) == 1

    # 2. Cannot approve draft directly before submit
    assert (
        await api_client.post(
            f"/api/v1/projects/{project_id}/articles/{v1['id']}/decide",
            json={"decision": "approved"},
            headers=headers,
        )
    ).status_code == 409

    # 3. Edit v1 -> creates immutable v2, v1 unchanged
    edit_res = await api_client.patch(
        f"/api/v1/projects/{project_id}/articles/{v1['id']}",
        json={
            "title": "عنوان ویرایش‌شده مقاله",
            "excerpt": "چکیده جدید",
            "blocks": [
                {"type": "core/heading", "level": 2, "content": "بخش اول"},
                {"type": "core/paragraph", "content": "متن ویرایش‌شده مقاله."},
            ],
        },
        headers=headers,
    )
    assert edit_res.status_code == 200
    v2 = edit_res.json()
    assert v2["id"] != v1["id"]
    assert v2["version"] == 2
    assert v2["status"] == "draft"
    assert v2["ready_for_handoff"] is False
    assert v2["cost_basis"] == "unknown"

    async with factory() as session:
        v1_row = await session.get(Article, v1["id"])
        assert v1_row is not None
        assert v1_row.title == "راهنمای کامل خرید کفش کوهنوردی"

    # 4. Submit & Approve v2
    sub2 = await api_client.post(
        f"/api/v1/projects/{project_id}/articles/{v2['id']}/submit", headers=headers
    )
    assert sub2.status_code == 200
    assert sub2.json()["status"] == "pending_approval"

    app2 = await api_client.post(
        f"/api/v1/projects/{project_id}/articles/{v2['id']}/decide",
        json={"decision": "approved", "note": "تأیید نسخه ۲"},
        headers=headers,
    )
    assert app2.status_code == 200
    assert app2.json()["status"] == "approved"
    assert app2.json()["ready_for_handoff"] is True

    # 5. Editing approved v2 creates unapproved v3; v2 retains historical approval
    edit3 = await api_client.patch(
        f"/api/v1/projects/{project_id}/articles/{v2['id']}",
        json={
            "title": "نسخه سوم مقاله",
            "blocks": [{"type": "core/paragraph", "content": "متن نسخه سوم."}],
        },
        headers=headers,
    )
    assert edit3.status_code == 200
    v3 = edit3.json()
    assert v3["version"] == 3
    assert v3["status"] == "draft"
    assert v3["ready_for_handoff"] is False

    await api_client.post(
        f"/api/v1/projects/{project_id}/articles/{v3['id']}/submit", headers=headers
    )
    app3 = await api_client.post(
        f"/api/v1/projects/{project_id}/articles/{v3['id']}/decide",
        json={"decision": "approved", "note": "تأیید نسخه ۳"},
        headers=headers,
    )
    assert app3.status_code == 200
    assert app3.json()["ready_for_handoff"] is True

    async with factory() as session:
        v2_row = await session.get(Article, v2["id"])
        v3_row = await session.get(Article, v3["id"])
        proj_row = await session.get(ContentProject, project_id)
        assert v2_row is not None and v3_row is not None and proj_row is not None
        assert v2_row.status == "approved"
        assert v2_row.decision_note == "تأیید نسخه ۲"
        assert v2_row.ready_for_handoff is False
        assert v3_row.ready_for_handoff is True
        assert proj_row.approved_article_id == v3["id"]

    # 5b. Submitting and rejecting older v1 preserves approved v3 pointer & ready_for_handoff
    sub_v1 = await api_client.post(
        f"/api/v1/projects/{project_id}/articles/{v1['id']}/submit", headers=headers
    )
    assert sub_v1.status_code == 200
    rej_v1 = await api_client.post(
        f"/api/v1/projects/{project_id}/articles/{v1['id']}/decide",
        json={"decision": "rejected", "note": "نسخه قدیمی رد شد"},
        headers=headers,
    )
    assert rej_v1.status_code == 200
    assert rej_v1.json()["status"] == "rejected"
    assert rej_v1.json()["ready_for_handoff"] is False

    async with factory() as session:
        v3_after = await session.get(Article, v3["id"])
        proj_after = await session.get(ContentProject, project_id)
        assert v3_after is not None and proj_after is not None
        assert v3_after.status == "approved"
        assert v3_after.ready_for_handoff is True
        assert proj_after.approved_article_id == v3["id"]

    # 6. Unavailable usage/cost remains unknown
    monkeypatch.setattr(
        ProviderRegistry, "build_adapter", lambda _self, _p: _MockArticleLLM("no_usage")
    )
    gen4 = await api_client.post(
        f"/api/v1/projects/{project_id}/articles/generate", headers=headers
    )
    assert gen4.status_code == 201
    v4 = gen4.json()
    assert v4["version"] == 4
    assert v4["input_tokens"] is None
    assert v4["measured_cost_usd"] is None
    assert v4["cost_basis"] == "unknown"


@pytest.mark.asyncio
async def test_cp02_tenant_isolation_rbac_and_composite_fks(
    api_client: AsyncClient, db_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids_a = await _seed_project(session, "tenant-art-a", approve_brief=True)
        ids_b = await _seed_project(session, "tenant-art-b", approve_brief=True)

        art_a = Article(
            tenant_id="tenant-art-a",
            project_id=ids_a["project_id"],
            site_id=ids_a["site_id"],
            brief_id=ids_a["brief_id"],
            version=1,
            status="draft",
            ready_for_handoff=False,
            title="Article A",
            language="fa",
            blocks_json=[{"type": "core/paragraph", "content": "متن"}],
            serialized_html="<!-- wp:paragraph -->\n<p>متن</p>\n<!-- /wp:paragraph -->",
            word_count=1,
        )
        session.add(art_a)
        await session.commit()
        art_a_id = art_a.id

        # DB composite FK rejects cross-tenant brief/project reference
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                session.add(
                    Article(
                        tenant_id="tenant-art-a",
                        project_id=ids_a["project_id"],
                        site_id=ids_a["site_id"],
                        brief_id=ids_b["brief_id"],
                        version=2,
                        status="draft",
                        ready_for_handoff=False,
                        title="Bad Cross-Tenant Brief",
                        language="fa",
                        blocks_json=[],
                        serialized_html="",
                        word_count=0,
                    )
                )
                await session.flush()

        # DB composite FK rejects cross-tenant approved_article_id
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                proj_b = await session.get(ContentProject, ids_b["project_id"])
                assert proj_b is not None
                proj_b.approved_article_id = art_a_id
                await session.flush()
        await session.rollback()

    # API cross-tenant isolation -> 404
    assert (
        await api_client.get(
            f"/api/v1/projects/{ids_a['project_id']}/articles",
            headers={"X-Tenant-Id": "tenant-art-b"},
        )
    ).status_code == 404

    # RBAC: viewer can read, cannot mutate
    app = api_client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        tenant_id="tenant-art-a", actor="viewer-1", role="viewer", user_id="viewer-1"
    )
    try:
        assert (
            await api_client.get(f"/api/v1/projects/{ids_a['project_id']}/articles")
        ).status_code == 200
        assert (
            await api_client.post(f"/api/v1/projects/{ids_a['project_id']}/articles/generate")
        ).status_code == 403
        assert (
            await api_client.patch(
                f"/api/v1/projects/{ids_a['project_id']}/articles/{art_a_id}",
                json={
                    "title": "Blocked",
                    "blocks": [{"type": "core/paragraph", "content": "x"}],
                },
            )
        ).status_code == 403
        assert (
            await api_client.post(
                f"/api/v1/projects/{ids_a['project_id']}/articles/{art_a_id}/submit"
            )
        ).status_code == 403
        assert (
            await api_client.post(
                f"/api/v1/projects/{ids_a['project_id']}/articles/{art_a_id}/decide",
                json={"decision": "approved"},
            )
        ).status_code == 403
    finally:
        app.dependency_overrides.pop(get_tenant_context, None)

    # Same editor can submit & approve per ICPE EDITOR_ROLES policy
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        tenant_id="tenant-art-a", actor="editor-1", role="editor", user_id="editor-1"
    )
    try:
        sub_ed = await api_client.post(
            f"/api/v1/projects/{ids_a['project_id']}/articles/{art_a_id}/submit"
        )
        assert sub_ed.status_code == 200
        app_ed = await api_client.post(
            f"/api/v1/projects/{ids_a['project_id']}/articles/{art_a_id}/decide",
            json={"decision": "approved"},
        )
        assert app_ed.status_code == 200
        assert app_ed.json()["ready_for_handoff"] is True
    finally:
        app.dependency_overrides.pop(get_tenant_context, None)


@pytest.mark.asyncio
async def test_cp02_concurrent_article_edits_and_conflict_handling(
    db_engine: AsyncEngine,
) -> None:
    tenant_id = "tenant-cp02-conc"
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids = await _seed_project(session, tenant_id, approve_brief=True)
        art_repo = ArticleRepository()
        v1 = await art_repo.create_article(
            session,
            tenant_id=tenant_id,
            project_id=ids["project_id"],
            site_id=ids["site_id"],
            brief_id=ids["brief_id"],
            version=1,
            title="Base v1",
            slug=None,
            excerpt=None,
            language="fa",
            blocks_json=[{"type": "core/paragraph", "content": "اول"}],
            serialized_html="<!-- wp:paragraph -->\n<p>اول</p>\n<!-- /wp:paragraph -->",
            word_count=1,
            ai_provider_name=None,
            ai_model_key=None,
            ai_correlation_id=None,
            input_tokens=None,
            output_tokens=None,
            measured_cost_usd=None,
            estimated_cost_usd=None,
            cost_basis="unknown",
        )
        await session.commit()
        v1_id = v1.id

        # Duplicate version insert raises controlled ValidationConflictError (not IntegrityError)
        with pytest.raises(ValidationConflictError):
            async with session.begin_nested():
                await art_repo.create_article(
                    session,
                    tenant_id=tenant_id,
                    project_id=ids["project_id"],
                    site_id=ids["site_id"],
                    brief_id=ids["brief_id"],
                    version=1,
                    title="Dup v1",
                    slug=None,
                    excerpt=None,
                    language="fa",
                    blocks_json=[{"type": "core/paragraph", "content": "تکراری"}],
                    serialized_html="",
                    word_count=1,
                    ai_provider_name=None,
                    ai_model_key=None,
                    ai_correlation_id=None,
                    input_tokens=None,
                    output_tokens=None,
                    measured_cost_usd=None,
                    estimated_cost_usd=None,
                    cost_basis="unknown",
                )

    # Simultaneous edits across two independent PostgreSQL sessions serialize cleanly
    svc = ArticleService(
        project_repo=ContentProjectRepository(),
        article_repo=ArticleRepository(),
        task_router=TaskRouter.__new__(TaskRouter),
    )

    async def _edit_in_tx(label: str) -> int:
        async with factory() as s:
            created = await svc.update_article(
                s,
                tenant_id=tenant_id,
                project_id=ids["project_id"],
                article_id=v1_id,
                body=ArticleUpdateRequest(
                    title=f"Concurrent {label}",
                    blocks=[ParagraphBlock(content=f"متن {label}")],
                ),
                actor=f"editor-{label}",
            )
            await s.commit()
            return created.version

    versions = await asyncio.gather(_edit_in_tx("A"), _edit_in_tx("B"))
    assert sorted(versions) == [2, 3]


@pytest.mark.asyncio
async def test_generate_article_rejects_stale_approved_brief_after_ai_call(
    api_client: AsyncClient, db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = "tenant-cp02-stale-brief"
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        ids = await _seed_project(session, tenant_id, approve_brief=True)

    headers = {"X-Tenant-Id": tenant_id}
    await _enable_nine_router(api_client, headers)

    class _ConcurrentBriefReplaceLLM(_MockArticleLLM):
        def __init__(self, action: str) -> None:
            super().__init__("success")
            self._action = action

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
            async with factory() as s:
                proj = await s.get(ContentProject, ids["project_id"])
                assert proj is not None
                if self._action == "replace_with_v2":
                    old_brief = await s.get(ContentBrief, ids["brief_id"])
                    assert old_brief is not None
                    old_brief.status = "superseded"
                    old_brief.eligible_for_production = False
                    v2 = ContentBrief(
                        tenant_id=tenant_id,
                        project_id=ids["project_id"],
                        site_id=ids["site_id"],
                        version=2,
                        status="approved",
                        eligible_for_production=True,
                        brief_json=_valid_brief_payload("عنوان نسخه ۲"),
                    )
                    s.add(v2)
                    await s.flush()
                    proj.approved_brief_id = v2.id
                    ids["brief_v2_id"] = v2.id
                    await s.commit()
                elif self._action == "revoke_v2":
                    v2_brief = await s.get(ContentBrief, ids["brief_v2_id"])
                    assert v2_brief is not None
                    v2_brief.status = "draft"
                    v2_brief.eligible_for_production = False
                    await s.commit()
            return await super().generate_text(
                model_key=model_key,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_mode=json_mode,
                temperature=temperature,
                timeout_seconds=timeout_seconds,
            )

    # Case 1: Approved brief replaced during in-flight AI call -> 409 Conflict
    monkeypatch.setattr(
        ProviderRegistry,
        "build_adapter",
        lambda _self, _p: _ConcurrentBriefReplaceLLM("replace_with_v2"),
    )
    res_replaced = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/generate",
        headers=headers,
    )
    assert res_replaced.status_code == 409
    assert "changed" in res_replaced.json()["detail"].lower()

    # Case 2: Active approved brief revoked during in-flight AI call -> 409 Conflict
    monkeypatch.setattr(
        ProviderRegistry,
        "build_adapter",
        lambda _self, _p: _ConcurrentBriefReplaceLLM("revoke_v2"),
    )
    res_revoked = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/articles/generate",
        headers=headers,
    )
    assert res_revoked.status_code == 409
    assert "no longer approved" in res_revoked.json()["detail"].lower()

    # Verify zero articles were persisted for this project
    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(Article).where(
                        Article.tenant_id == tenant_id,
                        Article.project_id == ids["project_id"],
                    )
                )
            )
            .scalars()
            .all()
        )
        assert rows == []
