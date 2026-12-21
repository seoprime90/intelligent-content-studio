"""CP04-PR4 tests: Rank Math SEO sync, read-back verification, and partial-sync recovery."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Literal

import httpx
import pytest
import respx
from fastapi import Header
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from icpe.db.models import (
    Article,
    ArticleSeoEnrichment,
    ContentBrief,
    ContentProject,
    Site,
    SiteIntegration,
    Tenant,
)
from icpe.db.wp_models import (
    WordPressPostMapping,
    WordPressSiteCapability,
    WordPressSyncJob,
)
from icpe.integrations.rankmath import (
    APPROVED_RANKMATH_KEYS,
    RankMathAdapter,
    build_approved_rankmath_meta,
)
from icpe.security.auth import (
    TenantContext,
    get_authoritative_tenant_context,
    get_tenant_context,
)
from icpe.workers.wp_sync_worker import WordPressSyncWorker


async def _seed_rankmath_project(
    db: AsyncSession,
    *,
    tenant_id: str,
    advertised_mode: Literal["rest_meta", "rankmath_api", "none"] = "rest_meta",
    rankmath_detected: bool = True,
    base_url: str = "https://wp-rm.example",
) -> dict[str, str]:
    uid = uuid.uuid4().hex[:8]
    db.add(Tenant(id=tenant_id, name=f"Tenant {tenant_id}", status="active"))
    await db.flush()

    site = Site(
        id=f"site_{uid}",
        tenant_id=tenant_id,
        name="RankMath Site",
        domain="wp-rm.example",
        base_url=base_url,
        cms_type="wordpress",
        language="fa",
        status="active",
    )
    db.add(site)
    await db.flush()

    db.add(
        SiteIntegration(
            id=f"int_{uid}",
            tenant_id=tenant_id,
            site_id=site.id,
            provider="wordpress",
            status="connected",
            config_json={"base_url": base_url, "username": "wp-bot"},
            encrypted_credentials="",
        )
    )
    db.add(
        WordPressSiteCapability(
            id=f"cap_{uid}",
            tenant_id=tenant_id,
            site_id=site.id,
            wp_version="6.6.2",
            rest_api_available=True,
            gutenberg_supported=True,
            post_types_json=[{"slug": "post", "rest_base": "posts"}],
            categories_json=[],
            tags_json=[],
            media_upload_supported=False,
            rankmath_detected=rankmath_detected,
            rankmath_advertised_mode=advertised_mode,
            rankmath_write_verified=False,
            icpe_correlation_meta_advertised=True,
            icpe_correlation_meta_verified=True,
        )
    )

    project = ContentProject(
        id=f"proj_{uid}",
        tenant_id=tenant_id,
        site_id=site.id,
        title="پروژه همگام‌سازی سئو",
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
        title="مقاله تستی رنک‌مث",
        language="fa",
        blocks_json=[{"type": "core/paragraph", "content": "محتوای تستی برای سئو."}],
        serialized_html="<p>محتوای تستی برای سئو.</p>",
        word_count=4,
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
        seo_title="عنوان سئو رنک‌مث",
        meta_description="توضیحات متای رنک‌مث",
        slug="rankmath-persian-draft",
        canonical_url="https://wp-rm.example/rankmath-persian-draft/",
        robots_json={"index": True, "follow": True},
        focus_keyword="رنک‌مث",
        secondary_keywords_json=["سئو وردپرس"],
        internal_links_json=[],
        external_links_json=[],
        schema_json={"@type": "Article", "headline": "Must NOT be synced in V1"},
        rank_math_payload_json={
            "rank_math_title": "عنوان سئو رنک‌مث",
            "rank_math_description": "توضیحات متای رنک‌مث",
            "rank_math_focus_keyword": "رنک‌مث, سئو وردپرس",
            "rank_math_canonical_url": "https://wp-rm.example/rankmath-persian-draft/",
            "rank_math_robots": ["index", "follow"],
            "rank_math_schema_Article": {"should_be_stripped": True},
        },
        seo_score=95,
        validation_results_json=[],
        validation_passed=True,
        cost_basis="unknown",
    )
    db.add(seo)
    await db.flush()

    project.approved_article_id = article.id
    project.approved_seo_enrichment_id = seo.id
    await db.commit()
    return {
        "tenant_id": tenant_id,
        "site_id": site.id,
        "project_id": project.id,
        "article_id": article.id,
        "seo_id": seo.id,
    }


def test_build_approved_rankmath_meta_filters_to_v1_five_fields() -> None:
    meta = build_approved_rankmath_meta(
        seo_title="  Title  ",
        meta_description="  Desc  ",
        focus_keyword="kw1",
        secondary_keywords=["kw2", "kw1"],
        canonical_url="https://wp-rm.example/p/",
        robots_json={"index": True, "follow": True},
    )
    assert set(meta.keys()) == set(APPROVED_RANKMATH_KEYS)
    assert meta["rank_math_title"] == "Title"
    assert meta["rank_math_description"] == "Desc"
    assert meta["rank_math_focus_keyword"] == "kw1, kw2"
    assert meta["rank_math_canonical_url"] == "https://wp-rm.example/p/"
    assert meta["rank_math_robots"] == ["index", "follow"]
    assert "rank_math_schema_Article" not in meta
    assert "schema_json_ld" not in meta


@pytest.mark.asyncio
async def test_phase2_rest_meta_sync_and_readback_succeeds(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    ids = await _seed_rankmath_project(
        db_session, tenant_id="tenant-rm-ok", advertised_mode="rest_meta"
    )
    headers = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1", "X-Role": "editor"}

    resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers,
        json={"confirm_draft_only": True},
    )
    assert resp.status_code == 202
    job_id = resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="worker-rm-1")

    post_payloads: list[dict[str, object]] = []
    expected_meta = {
        "rank_math_title": "عنوان سئو رنک‌مث",
        "rank_math_description": "توضیحات متای رنک‌مث",
        "rank_math_focus_keyword": "رنک‌مث, سئو وردپرس",
        "rank_math_canonical_url": "https://wp-rm.example/rankmath-persian-draft/",
        "rank_math_robots": ["index", "follow"],
    }

    with respx.mock(assert_all_called=False) as mock:

        def _handle_post_create(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            post_payloads.append(payload)
            return httpx.Response(
                201,
                json={
                    "id": 501,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "link": "https://wp-rm.example/?p=501&preview=true",
                    "slug": "rankmath-persian-draft",
                    "title": {"raw": payload["title"]},
                    "content": {"raw": payload["content"]},
                },
            )

        def _handle_post_update_meta(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            post_payloads.append(payload)
            return httpx.Response(200, json={"id": 501, "status": "draft", "meta": expected_meta})

        mock.get("https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[])
        )
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts").mock(side_effect=_handle_post_create)
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/501").mock(
            side_effect=_handle_post_update_meta
        )
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/501").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 501,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "link": "https://wp-rm.example/?p=501&preview=true",
                    "slug": "rankmath-persian-draft",
                    "title": {"raw": "مقاله تستی رنک‌مث"},
                    "content": {
                        "raw": (
                            "<!-- wp:paragraph -->\n"
                            "<p>محتوای تستی برای سئو.</p>\n"
                            "<!-- /wp:paragraph -->"
                        )
                    },
                    "meta": expected_meta,
                },
            )
        )
        assert await worker.poll_once() == 1

    # First call creates draft; second call updates meta ONLY (never status/title/content/slug)
    assert len(post_payloads) == 2
    meta_call = post_payloads[1]
    assert set(meta_call.keys()) == {"meta"}
    sent_meta = meta_call["meta"]
    assert isinstance(sent_meta, dict)
    assert set(sent_meta.keys()) == set(APPROVED_RANKMATH_KEYS)
    assert "rank_math_schema_Article" not in sent_meta
    assert "schema_json_ld" not in sent_meta

    job_data = (await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers)).json()
    assert job_data["status"] == "completed"
    assert job_data["wp_post_id"] == "501"
    steps = [e["step"] for e in job_data["events"]]
    assert "rankmath_synced" in steps

    mapping_data = (
        await api_client.get(
            f"/api/v1/projects/{ids['project_id']}/wordpress/mapping", headers=headers
        )
    ).json()
    assert mapping_data["sync_status"] == "synced"
    assert mapping_data["wp_post_id"] == "501"

    cap = (
        await db_session.execute(
            select(WordPressSiteCapability).where(WordPressSiteCapability.site_id == ids["site_id"])
        )
    ).scalar_one()
    assert cap.rankmath_write_verified is True


@pytest.mark.asyncio
async def test_phase2_rankmath_api_strategy_and_strict_fallback_rules() -> None:
    adapter = RankMathAdapter(
        base_url="https://wp-rm.example", username="wp-bot", app_password="pw"
    )
    meta = {
        "rank_math_title": "T",
        "rank_math_description": "D",
        "rank_math_focus_keyword": "kw",
        "rank_math_canonical_url": "https://wp-rm.example/p/",
        "rank_math_robots": ["index", "follow"],
    }

    # 1. Explicit rankmath_api strategy uses /wp-json/rankmath/v1/updateMeta + readback
    with respx.mock(assert_all_called=False) as mock:
        update_meta_calls = 0

        def _rm_api(request: httpx.Request) -> httpx.Response:
            nonlocal update_meta_calls
            update_meta_calls += 1
            body = json.loads(request.content.decode("utf-8"))
            assert body["objectType"] == "post"
            assert body["objectID"] == 502
            assert set(body["meta"].keys()) == set(APPROVED_RANKMATH_KEYS)
            return httpx.Response(200, json={"success": True})

        mock.post("https://wp-rm.example/wp-json/rankmath/v1/updateMeta").mock(side_effect=_rm_api)
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/502").mock(
            return_value=httpx.Response(200, json={"id": 502, "status": "draft", "meta": meta})
        )
        res = await adapter.sync_post_meta(
            wp_post_id="502", meta=meta, advertised_mode="rankmath_api", rankmath_detected=True
        )
        assert res.ok is True
        assert res.verified is True
        assert res.strategy_used == "rankmath_api"
        assert update_meta_calls == 1

    # 2. Explicit REST meta incompatibility (400 rest_invalid_param on meta) FAILS CLOSED
    # when Rank Math API is NOT explicitly advertised/verified, even if rankmath_detected=True
    with respx.mock(assert_all_called=False) as mock:
        fallback_called = False

        def _no_fallback(request: httpx.Request) -> httpx.Response:
            nonlocal fallback_called
            fallback_called = True
            return httpx.Response(200, json={"success": True})

        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/503").mock(
            return_value=httpx.Response(
                400,
                json={
                    "code": "rest_invalid_param",
                    "message": "Invalid parameter(s): meta",
                    "data": {"params": {"meta": "meta is not registered"}},
                },
            )
        )
        mock.post("https://wp-rm.example/wp-json/rankmath/v1/updateMeta").mock(
            side_effect=_no_fallback
        )
        res = await adapter.sync_post_meta(
            wp_post_id="503",
            meta=meta,
            advertised_mode="rest_meta",
            rankmath_detected=True,
            rankmath_api_available=False,
        )
        assert res.ok is False
        assert res.verified is False
        assert res.error_code == "rankmath_meta_unwritable"
        assert fallback_called is False

    # 3. Fallback is allowed ONLY when BOTH rest_invalid_param on `meta` AND
    # Rank Math API capability is explicitly advertised/verified
    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/503").mock(
            return_value=httpx.Response(
                400,
                json={
                    "code": "rest_invalid_param",
                    "message": "Invalid parameter(s): meta",
                    "data": {"params": {"meta": "meta is not registered"}},
                },
            )
        )
        mock.post("https://wp-rm.example/wp-json/rankmath/v1/updateMeta").mock(
            return_value=httpx.Response(200, json={"success": True})
        )
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/503").mock(
            return_value=httpx.Response(200, json={"id": 503, "status": "draft", "meta": meta})
        )
        res = await adapter.sync_post_meta(
            wp_post_id="503",
            meta=meta,
            advertised_mode="rest_meta",
            rankmath_detected=True,
            rankmath_api_available=True,
        )
        assert res.ok is True
        assert res.verified is True
        assert res.strategy_used == "rankmath_api"

    # 4. Generic 400, 401/403, or 5xx NEVER falls back to rankmath/v1/updateMeta
    # even when rankmath_api_available=True
    for status_code, payload in [
        (400, {"code": "rest_bad_request", "message": "Generic 400"}),
        (403, {"code": "rest_cannot_edit", "message": "Forbidden"}),
        (401, {"code": "rest_unauthorized", "message": "Unauthorized"}),
        (502, {"code": "bad_gateway", "message": "Upstream error"}),
    ]:
        with respx.mock(assert_all_called=False) as mock:
            fallback_called = False

            def _should_not_run(request: httpx.Request) -> httpx.Response:
                nonlocal fallback_called
                fallback_called = True
                return httpx.Response(200)

            mock.post("https://wp-rm.example/wp-json/wp/v2/posts/504").mock(
                return_value=httpx.Response(status_code, json=payload)
            )
            mock.post("https://wp-rm.example/wp-json/rankmath/v1/updateMeta").mock(
                side_effect=_should_not_run
            )
            res = await adapter.sync_post_meta(
                wp_post_id="504",
                meta=meta,
                advertised_mode="rest_meta",
                rankmath_detected=True,
                rankmath_api_available=True,
            )
            assert res.ok is False
            assert res.verified is False
            assert fallback_called is False


@pytest.mark.asyncio
async def test_readback_mismatch_marks_partial_failure_and_preserves_draft(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    ids = await _seed_rankmath_project(
        db_session, tenant_id="tenant-rm-mismatch", advertised_mode="rest_meta"
    )
    headers = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1", "X-Role": "editor"}

    resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers,
        json={"confirm_draft_only": True},
    )
    job_id = resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="worker-rm-mm")

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[])
        )
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 601,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "link": "https://wp-rm.example/?p=601&preview=true",
                    "slug": "rankmath-persian-draft",
                    "title": {"raw": "مقاله تستی رنک‌مث"},
                    "content": {
                        "raw": (
                            "<!-- wp:paragraph -->\n"
                            "<p>محتوای تستی برای سئو.</p>\n"
                            "<!-- /wp:paragraph -->"
                        )
                    },
                },
            )
        )
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/601").mock(
            return_value=httpx.Response(200, json={"id": 601, "status": "draft", "meta": {}})
        )
        mock.request("OPTIONS", "https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(404)
        )
        # Read-back returns mismatched title and missing description
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/601").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 601,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "title": {"raw": "مقاله تستی رنک‌مث"},
                    "content": {
                        "raw": (
                            "<!-- wp:paragraph -->\n"
                            "<p>محتوای تستی برای سئو.</p>\n"
                            "<!-- /wp:paragraph -->"
                        )
                    },
                    "meta": {"rank_math_title": "wrong-title"},
                },
            )
        )
        assert await worker.poll_once() == 1

    job_data = (await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers)).json()
    assert job_data["status"] == "partial_failure"
    assert job_data["error_code"] == "rankmath_readback_mismatch"
    assert job_data["wp_post_id"] == "601"

    mapping_data = (
        await api_client.get(
            f"/api/v1/projects/{ids['project_id']}/wordpress/mapping", headers=headers
        )
    ).json()
    assert mapping_data["sync_status"] == "partial_seo_failed"
    assert mapping_data["wp_post_id"] == "601"

    cap = (
        await db_session.execute(
            select(WordPressSiteCapability).where(WordPressSiteCapability.site_id == ids["site_id"])
        )
    ).scalar_one()
    assert cap.rankmath_write_verified is False


@pytest.mark.asyncio
async def test_retry_seo_sync_and_manual_endpoint_do_not_duplicate_drafts(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    ids = await _seed_rankmath_project(
        db_session, tenant_id="tenant-rm-retry", advertised_mode="none", rankmath_detected=False
    )
    headers_editor = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1", "X-Role": "editor"}
    headers_viewer = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "viewer-1", "X-Role": "viewer"}
    headers_other = {"X-Tenant-Id": "tenant-other", "X-Dev-User": "owner-2", "X-Role": "owner"}

    async def _role_ctx(
        x_tenant_id: str = Header(alias="X-Tenant-Id"),
        x_dev_user: str = Header(default="actor", alias="X-Dev-User"),
        x_role: str = Header(default="editor", alias="X-Role"),
    ) -> TenantContext:
        return TenantContext(
            tenant_id=x_tenant_id, actor=x_dev_user, role=x_role, user_id=x_dev_user
        )

    app = api_client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_tenant_context] = _role_ctx
    app.dependency_overrides[get_authoritative_tenant_context] = _role_ctx

    # Enqueue create_draft while capability is "none" -> draft created, job ends in partial_failure
    create_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers_editor,
        json={"confirm_draft_only": True},
    )
    assert create_resp.status_code == 202
    job_id = create_resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="worker-rm-retry")

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[])
        )
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 701,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "link": "https://wp-rm.example/?p=701&preview=true",
                    "slug": "rankmath-persian-draft",
                    "title": {"raw": "مقاله تستی رنک‌مث"},
                    "content": {
                        "raw": (
                            "<!-- wp:paragraph -->\n"
                            "<p>محتوای تستی برای سئو.</p>\n"
                            "<!-- /wp:paragraph -->"
                        )
                    },
                },
            )
        )
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/701").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 701,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "title": {"raw": "مقاله تستی رنک‌مث"},
                    "content": {
                        "raw": (
                            "<!-- wp:paragraph -->\n"
                            "<p>محتوای تستی برای سئو.</p>\n"
                            "<!-- /wp:paragraph -->"
                        )
                    },
                },
            )
        )
        assert await worker.poll_once() == 1

    job_after_p1 = (
        await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers_editor)
    ).json()
    assert job_after_p1["status"] == "partial_failure"
    assert job_after_p1["error_code"] == "rankmath_meta_unwritable"

    # Admin enables register_post_meta on WordPress -> capability updated to rest_meta
    cap = (
        await db_session.execute(
            select(WordPressSiteCapability).where(WordPressSiteCapability.site_id == ids["site_id"])
        )
    ).scalar_one()
    cap.rankmath_detected = True
    cap.rankmath_advertised_mode = "rest_meta"
    await db_session.commit()

    # Role & tenant checks on /seo-sync and /retry
    assert (
        await api_client.post(
            f"/api/v1/projects/{ids['project_id']}/wordpress/seo-sync", headers=headers_viewer
        )
    ).status_code == 403
    assert (
        await api_client.post(
            f"/api/v1/projects/{ids['project_id']}/wordpress/seo-sync", headers=headers_other
        )
    ).status_code == 404
    assert (
        await api_client.post(f"/api/v1/wordpress/jobs/{job_id}/retry", headers=headers_other)
    ).status_code == 404

    # Retry the partial_failure job -> converts to retry_seo_sync
    retry_resp = await api_client.post(
        f"/api/v1/wordpress/jobs/{job_id}/retry", headers=headers_editor
    )
    assert retry_resp.status_code == 200
    assert retry_resp.json()["job_type"] == "retry_seo_sync"
    assert retry_resp.json()["status"] == "queued"

    expected_meta = {
        "rank_math_title": "عنوان سئو رنک‌مث",
        "rank_math_description": "توضیحات متای رنک‌مث",
        "rank_math_focus_keyword": "رنک‌مث, سئو وردپرس",
        "rank_math_canonical_url": "https://wp-rm.example/rankmath-persian-draft/",
        "rank_math_robots": ["index", "follow"],
    }
    create_calls = 0
    meta_calls: list[dict[str, object]] = []
    with respx.mock(assert_all_called=False) as mock:

        def _no_create(request: httpx.Request) -> httpx.Response:
            nonlocal create_calls
            create_calls += 1
            return httpx.Response(201, json={"id": 999})

        def _meta_update(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            meta_calls.append(payload)
            return httpx.Response(200, json={"id": 701, "status": "draft", "meta": expected_meta})

        mock.post("https://wp-rm.example/wp-json/wp/v2/posts").mock(side_effect=_no_create)
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/701").mock(side_effect=_meta_update)
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/701").mock(
            return_value=httpx.Response(
                200, json={"id": 701, "status": "draft", "meta": expected_meta}
            )
        )
        assert await worker.poll_once() == 1

    assert create_calls == 0
    assert len(meta_calls) == 1
    assert set(meta_calls[0].keys()) == {"meta"}

    completed = (
        await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers_editor)
    ).json()
    assert completed["status"] == "completed"

    # Dedicated POST /seo-sync endpoint also enqueues retry_seo_sync cleanly
    seo_sync_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/seo-sync", headers=headers_editor
    )
    assert seo_sync_resp.status_code == 202
    seo_job_id = seo_sync_resp.json()["id"]
    assert seo_sync_resp.json()["job_type"] == "retry_seo_sync"
    assert seo_sync_resp.json()["wp_post_id"] == "701"

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[])
        )
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts").mock(side_effect=_no_create)
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/701").mock(
            return_value=httpx.Response(
                200, json={"id": 701, "status": "draft", "meta": expected_meta}
            )
        )
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/701").mock(
            return_value=httpx.Response(
                200, json={"id": 701, "status": "draft", "meta": expected_meta}
            )
        )
        assert await worker.poll_once() == 1

    assert create_calls == 0
    seo_completed = (
        await api_client.get(f"/api/v1/wordpress/jobs/{seo_job_id}", headers=headers_editor)
    ).json()
    assert seo_completed["status"] == "completed"


@pytest.mark.asyncio
async def test_retry_seo_sync_fencing_prevents_stale_worker_update(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    ids = await _seed_rankmath_project(
        db_session, tenant_id="tenant-rm-fence", advertised_mode="rest_meta"
    )
    headers = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1", "X-Role": "editor"}

    db_session.add(
        WordPressPostMapping(
            id=f"map_{uuid.uuid4().hex[:8]}",
            tenant_id=ids["tenant_id"],
            site_id=ids["site_id"],
            project_id=ids["project_id"],
            article_id=ids["article_id"],
            article_version=1,
            seo_enrichment_id=ids["seo_id"],
            seo_version=1,
            wp_post_id="801",
            wp_post_type="post",
            requested_status="draft",
            remote_status="draft",
            sync_status="partial_seo_failed",
        )
    )
    await db_session.commit()

    resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/seo-sync", headers=headers
    )
    assert resp.status_code == 202
    job_id = resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="worker-rm-fence")

    # Simulate another worker stealing the lease mid-Phase-2 by bumping fencing_token during WP POST
    with respx.mock(assert_all_called=False) as mock:

        async def _steal_lease_then_ok(request: httpx.Request) -> httpx.Response:
            async with factory() as s:
                j = (
                    await s.execute(select(WordPressSyncJob).where(WordPressSyncJob.id == job_id))
                ).scalar_one()
                j.fencing_token += 1
                j.worker_id = "other-worker"
                await s.commit()
            return httpx.Response(200, json={"id": 801, "status": "draft", "meta": {}})

        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/801").mock(
            side_effect=_steal_lease_then_ok
        )
        mock.request("OPTIONS", "https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(404)
        )
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/801").mock(
            return_value=httpx.Response(200, json={"id": 801, "status": "draft", "meta": {}})
        )
        assert await worker.poll_once() == 1

    # Stale worker must NOT overwrite the job status or mapping
    job_row = (
        await db_session.execute(select(WordPressSyncJob).where(WordPressSyncJob.id == job_id))
    ).scalar_one()
    await db_session.refresh(job_row)
    assert job_row.worker_id == "other-worker"
    assert job_row.status == "running"


@pytest.mark.asyncio
async def test_worker_propagates_rankmath_api_available_and_enforces_fallback_policy(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    """Verify process_job -> _execute_rankmath_sync -> RankMathAdapter capability propagation."""
    ids = await _seed_rankmath_project(
        db_session,
        tenant_id="tenant-rm-worker-prop",
        advertised_mode="rest_meta",
        rankmath_detected=True,
    )
    headers = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1", "X-Role": "editor"}

    db_session.add(
        WordPressPostMapping(
            id=f"map_{uuid.uuid4().hex[:8]}",
            tenant_id=ids["tenant_id"],
            site_id=ids["site_id"],
            project_id=ids["project_id"],
            article_id=ids["article_id"],
            article_version=1,
            seo_enrichment_id=ids["seo_id"],
            seo_version=1,
            wp_post_id="901",
            wp_post_type="post",
            requested_status="draft",
            remote_status="draft",
            sync_status="draft_created",
        )
    )
    await db_session.commit()

    recorded_calls: list[dict[str, object]] = []

    class _SpyRankMathAdapter(RankMathAdapter):
        async def sync_post_meta(self, **kwargs: object) -> object:  # type: ignore[override]
            recorded_calls.append(dict(kwargs))
            return await super().sync_post_meta(**kwargs)  # type: ignore[arg-type]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(
        session_factory=factory,
        worker_id="worker-rm-prop",
        rankmath_adapter_factory=lambda **kw: _SpyRankMathAdapter(**kw),
    )

    # 1. rest_meta + rankmath_detected=True + 400 rest_invalid_param on `meta` ->
    # Worker MUST pass rankmath_api_available=False and deny fallback.
    seo_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/seo-sync", headers=headers
    )
    assert seo_resp.status_code == 202
    job_id = seo_resp.json()["id"]

    update_meta_calls = 0
    with respx.mock(assert_all_called=False) as mock:

        def _count_update_meta(request: httpx.Request) -> httpx.Response:
            nonlocal update_meta_calls
            update_meta_calls += 1
            return httpx.Response(200, json={"success": True})

        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/901").mock(
            return_value=httpx.Response(
                400,
                json={
                    "code": "rest_invalid_param",
                    "message": "Invalid parameter(s): meta",
                    "data": {"params": {"meta": "meta is not registered"}},
                },
            )
        )
        mock.post("https://wp-rm.example/wp-json/rankmath/v1/updateMeta").mock(
            side_effect=_count_update_meta
        )
        assert await worker.poll_once() == 1

    assert update_meta_calls == 0
    assert len(recorded_calls) == 1
    assert recorded_calls[0]["advertised_mode"] == "rest_meta"
    assert recorded_calls[0]["rankmath_detected"] is True
    assert recorded_calls[0]["rankmath_api_available"] is False

    job_after = (await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers)).json()
    assert job_after["status"] == "partial_failure"
    assert job_after["error_code"] == "rankmath_meta_unwritable"

    # 2. Generic 400, 401, 403, 502 in Worker path -> no fallback
    for code, body in [
        (400, {"code": "rest_bad_request", "message": "Generic 400"}),
        (401, {"code": "rest_unauthorized", "message": "Unauthorized"}),
        (403, {"code": "rest_cannot_edit", "message": "Forbidden"}),
        (502, {"code": "bad_gateway", "message": "Upstream error"}),
    ]:
        retry_r = await api_client.post(f"/api/v1/wordpress/jobs/{job_id}/retry", headers=headers)
        assert retry_r.status_code == 200
        with respx.mock(assert_all_called=False) as mock:
            mock.post("https://wp-rm.example/wp-json/wp/v2/posts/901").mock(
                return_value=httpx.Response(code, json=body)
            )
            mock.post("https://wp-rm.example/wp-json/rankmath/v1/updateMeta").mock(
                side_effect=_count_update_meta
            )
            assert await worker.poll_once() == 1
        assert update_meta_calls == 0
        j_state = (await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers)).json()
        assert j_state["status"] == "partial_failure"

    # 3. Explicitly advertised rankmath_api mode -> Worker passes rankmath_api_available=True
    cap = (
        await db_session.execute(
            select(WordPressSiteCapability).where(WordPressSiteCapability.site_id == ids["site_id"])
        )
    ).scalar_one()
    cap.rankmath_advertised_mode = "rankmath_api"
    await db_session.commit()

    retry_ok = await api_client.post(f"/api/v1/wordpress/jobs/{job_id}/retry", headers=headers)
    assert retry_ok.status_code == 200

    expected_meta = {
        "rank_math_title": "عنوان سئو رنک‌مث",
        "rank_math_description": "توضیحات متای رنک‌مث",
        "rank_math_focus_keyword": "رنک‌مث, سئو وردپرس",
        "rank_math_canonical_url": "https://wp-rm.example/rankmath-persian-draft/",
        "rank_math_robots": ["index", "follow"],
    }
    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://wp-rm.example/wp-json/rankmath/v1/updateMeta").mock(
            side_effect=_count_update_meta
        )
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/901").mock(
            return_value=httpx.Response(
                200, json={"id": 901, "status": "draft", "meta": expected_meta}
            )
        )
        assert await worker.poll_once() == 1

    assert update_meta_calls == 1
    assert recorded_calls[-1]["advertised_mode"] == "rankmath_api"
    assert recorded_calls[-1]["rankmath_api_available"] is True

    final_job = (await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers)).json()
    assert final_job["status"] == "completed"
    await db_session.refresh(cap)
    assert cap.rankmath_write_verified is True


@pytest.mark.asyncio
async def test_capability_driven_rankmath_verifies_readable_fields_and_tracks_unverified_fields(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    """Only REST-exposed Rank Math fields are verified; unexposed fields stay unverified."""
    ids = await _seed_rankmath_project(
        db_session, tenant_id="tenant-rm-cap-driven", advertised_mode="rest_meta"
    )
    headers = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1", "X-Role": "editor"}

    resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers,
        json={"confirm_draft_only": True},
    )
    assert resp.status_code == 202
    job_id = resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="worker-rm-cap")

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[])
        )
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 910,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "link": "https://wp-rm.example/?p=910&preview=true",
                    "slug": "rankmath-persian-draft",
                    "title": {"raw": "مقاله تستی رنک‌مث"},
                    "content": {
                        "raw": (
                            "<!-- wp:paragraph -->\n"
                            "<p>محتوای تستی برای سئو.</p>\n"
                            "<!-- /wp:paragraph -->"
                        )
                    },
                },
            )
        )
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/910").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 910,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:02",
                    "meta": {},
                },
            )
        )
        mock.request("OPTIONS", "https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                200,
                json={
                    "schema": {
                        "properties": {
                            "meta": {
                                "properties": {
                                    "rank_math_title": {"type": "string"},
                                    "rank_math_description": {"type": "string"},
                                }
                            }
                        }
                    }
                },
            )
        )
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/910").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 910,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:02",
                    "link": "https://wp-rm.example/?p=910&preview=true",
                    "slug": "rankmath-persian-draft",
                    "title": {"raw": "مقاله تستی رنک‌مث"},
                    "content": {
                        "raw": (
                            "<!-- wp:paragraph -->\n"
                            "<p>محتوای تستی برای سئو.</p>\n"
                            "<!-- /wp:paragraph -->"
                        )
                    },
                    "meta": {
                        "rank_math_title": "عنوان سئو رنک‌مث",
                        "rank_math_description": "توضیحات متای رنک‌مث",
                        "_icpe_article_version": "1",
                    },
                },
            )
        )
        assert await worker.poll_once() == 1

    job_data = (await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers)).json()
    assert job_data["status"] == "completed"
    synced_evt = [e for e in job_data["events"] if e["step"] == "rankmath_synced"][0]
    assert synced_evt["details_json"]["verified"] is False
    assert set(synced_evt["details_json"]["verified_fields"]) == {
        "rank_math_title",
        "rank_math_description",
    }
    assert set(synced_evt["details_json"]["unverified_fields"]) == {
        "rank_math_focus_keyword",
        "rank_math_canonical_url",
        "rank_math_robots",
    }

    mapping_data = (
        await api_client.get(
            f"/api/v1/projects/{ids['project_id']}/wordpress/mapping", headers=headers
        )
    ).json()
    assert mapping_data["sync_status"] == "synced"
    assert mapping_data["remote_modified_gmt"] == "2026-12-06T12:00:02"

    cap = (
        await db_session.execute(
            select(WordPressSiteCapability).where(WordPressSiteCapability.site_id == ids["site_id"])
        )
    ).scalar_one()
    assert cap.rankmath_write_verified is False

    # Subsequent legitimate update_draft must NOT trigger remote_modified_drift.
    upd_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts/update",
        headers=headers,
        json={"expected_wp_post_id": "910", "confirm_draft_only": True},
    )
    assert upd_resp.status_code == 202
    upd_job_id = upd_resp.json()["id"]

    with respx.mock(assert_all_called=False) as mock:
        current_modified = "2026-12-06T12:00:02"
        current_title = "مقاله تستی رنک‌مث"
        current_content = "<!-- wp:paragraph --><p>محتوای تستی برای سئو.</p><!-- /wp:paragraph -->"

        def _get_910(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "id": 910,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": current_modified,
                    "link": "https://wp-rm.example/?p=910&preview=true",
                    "slug": "rankmath-persian-draft",
                    "title": {"raw": current_title},
                    "content": {"raw": current_content},
                    "meta": {
                        "rank_math_title": "عنوان سئو رنک‌مث",
                        "rank_math_description": "توضیحات متای رنک‌مث",
                        "_icpe_article_version": "1",
                    },
                },
            )

        def _post_910(request: httpx.Request) -> httpx.Response:
            nonlocal current_modified, current_title, current_content
            payload = json.loads(request.content.decode("utf-8"))
            if "title" in payload:
                current_title = str(payload["title"])
            if "content" in payload:
                current_content = str(payload["content"])
            current_modified = "2026-12-06T12:00:05"
            return httpx.Response(
                200,
                json={
                    "id": 910,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": current_modified,
                    "link": "https://wp-rm.example/?p=910&preview=true",
                    "slug": "rankmath-persian-draft",
                    "title": {"raw": current_title},
                    "content": {"raw": current_content},
                    "meta": {
                        "rank_math_title": "عنوان سئو رنک‌مث",
                        "rank_math_description": "توضیحات متای رنک‌مث",
                        "_icpe_article_version": "1",
                    },
                },
            )

        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/910").mock(side_effect=_get_910)
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/910").mock(side_effect=_post_910)
        mock.request("OPTIONS", "https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                200,
                json={
                    "schema": {
                        "properties": {
                            "meta": {
                                "properties": {
                                    "rank_math_title": {"type": "string"},
                                    "rank_math_description": {"type": "string"},
                                }
                            }
                        }
                    }
                },
            )
        )
        assert await worker.poll_once() == 1

    upd_job = (await api_client.get(f"/api/v1/wordpress/jobs/{upd_job_id}", headers=headers)).json()
    assert upd_job["status"] == "completed", f"upd_job={upd_job}"


@pytest.mark.asyncio
async def test_partial_failure_updates_remote_modified_gmt_and_preserves_genuine_drift(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    """Partial Rank Math failure updates remote_modified_gmt; genuine drift still blocks."""
    ids = await _seed_rankmath_project(
        db_session, tenant_id="tenant-rm-partial-gmt", advertised_mode="rest_meta"
    )
    headers = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1", "X-Role": "editor"}

    resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers,
        json={"confirm_draft_only": True},
    )
    assert resp.status_code == 202
    job_id = resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="worker-rm-pgmt")

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[])
        )
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 920,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "link": "https://wp-rm.example/?p=920&preview=true",
                    "slug": "rankmath-persian-draft",
                    "title": {"raw": "مقاله تستی رنک‌مث"},
                    "content": {
                        "raw": (
                            "<!-- wp:paragraph -->\n"
                            "<p>محتوای تستی برای سئو.</p>\n"
                            "<!-- /wp:paragraph -->"
                        )
                    },
                },
            )
        )
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/920").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 920,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:03",
                    "meta": {},
                },
            )
        )
        mock.request("OPTIONS", "https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                200,
                json={
                    "schema": {
                        "properties": {
                            "meta": {
                                "properties": {
                                    "rank_math_title": {"type": "string"},
                                    "rank_math_description": {"type": "string"},
                                }
                            }
                        }
                    }
                },
            )
        )
        # Readable rank_math_title is missing on readback -> genuine partial failure.
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/920").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 920,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:03",
                    "link": "https://wp-rm.example/?p=920&preview=true",
                    "slug": "rankmath-persian-draft",
                    "title": {"raw": "مقاله تستی رنک‌مث"},
                    "content": {
                        "raw": (
                            "<!-- wp:paragraph -->\n"
                            "<p>محتوای تستی برای سئو.</p>\n"
                            "<!-- /wp:paragraph -->"
                        )
                    },
                    "meta": {"rank_math_description": "توضیحات متای رنک‌مث"},
                },
            )
        )
        assert await worker.poll_once() == 1

    job_data = (await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers)).json()
    assert job_data["status"] == "partial_failure"
    mapping_data = (
        await api_client.get(
            f"/api/v1/projects/{ids['project_id']}/wordpress/mapping", headers=headers
        )
    ).json()
    assert mapping_data["sync_status"] == "partial_seo_failed"
    assert mapping_data["remote_modified_gmt"] == "2026-12-06T12:00:03"

    # Now simulate a genuine external edit in WordPress (modified_gmt -> 12:05:00).
    upd_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts/update",
        headers=headers,
        json={"expected_wp_post_id": "920", "confirm_draft_only": True},
    )
    assert upd_resp.status_code == 202
    upd_job_id = upd_resp.json()["id"]

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/920").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 920,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:05:00",
                    "title": {"raw": "Externally Edited"},
                    "content": {"raw": "<p>Externally edited</p>"},
                    "meta": {},
                },
            )
        )
        assert await worker.poll_once() == 1

    drift_job = (
        await api_client.get(f"/api/v1/wordpress/jobs/{upd_job_id}", headers=headers)
    ).json()
    assert drift_job["status"] == "requires_attention"
    assert drift_job["error_code"] == "remote_modified_drift"


@pytest.mark.asyncio
async def test_rankmath_zero_verifiable_fields_and_http_write_failure_fail_closed() -> None:
    """Zero verifiable fields and HTTP write errors must fail closed, never report verified."""
    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/930").mock(
            return_value=httpx.Response(
                200,
                json={"id": 930, "status": "draft", "modified_gmt": "2026-12-06T12:00:01"},
            )
        )
        mock.get("https://wp-rm.example/wp-json/wp/v2/posts/930").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 930,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:01",
                    "meta": {"footnotes": ""},
                },
            )
        )
        mock.request("OPTIONS", "https://wp-rm.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                200,
                json={
                    "schema": {
                        "properties": {"meta": {"properties": {"footnotes": {"type": "string"}}}}
                    }
                },
            )
        )
        async with httpx.AsyncClient() as client:
            adapter = RankMathAdapter(
                base_url="https://wp-rm.example",
                username="u",
                app_password="p",
                client=client,
            )
            res_zero = await adapter.sync_post_meta(
                wp_post_id="930",
                meta={"rank_math_title": "Title"},
                advertised_mode="rest_meta",
            )
            assert res_zero.ok is False
            assert res_zero.verified is False
            assert res_zero.error_code == "rankmath_readback_mismatch"
            assert res_zero.remote_modified_gmt == "2026-12-06T12:00:01"

        mock.post("https://wp-rm.example/wp-json/wp/v2/posts/931").mock(
            return_value=httpx.Response(500, json={"code": "internal_error"})
        )
        async with httpx.AsyncClient() as client:
            adapter = RankMathAdapter(
                base_url="https://wp-rm.example",
                username="u",
                app_password="p",
                client=client,
            )
            res_http = await adapter.sync_post_meta(
                wp_post_id="931",
                meta={"rank_math_title": "Title"},
                advertised_mode="rest_meta",
            )
            assert res_http.ok is False
            assert res_http.verified is False
            assert res_http.error_code == "rankmath_http_500"



@pytest.mark.asyncio
async def test_rankmath_schema_lookup_suppressed_http_error_is_logged_without_exception_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A swallowed OPTIONS failure must remain observable without logging remote error details."""
    with respx.mock(assert_all_called=False) as mock:
        mock.request(
            "OPTIONS", "https://wp-rm.example/wp-json/wp/v2/posts"
        ).mock(side_effect=httpx.ConnectError("synthetic-sensitive-transport-detail"))
        async with httpx.AsyncClient() as client:
            adapter = RankMathAdapter(
                base_url="https://wp-rm.example",
                username="synthetic-user",
                app_password="synthetic-password",
                client=client,
            )
            with caplog.at_level(logging.WARNING, logger="icpe.integrations.rankmath"):
                result = await adapter._fetch_exposed_rest_meta_keys(client)

    assert result is None
    assert "schema lookup request failed" in caplog.text
    assert "ConnectError" in caplog.text
    assert "synthetic-sensitive-transport-detail" not in caplog.text
    assert "synthetic-password" not in caplog.text
