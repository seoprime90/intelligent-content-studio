"""CP04-PR3 tests: WordPress draft worker, idempotency, fencing, update drift, and recovery."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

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
from icpe.db.session import open_tenant_session
from icpe.db.wp_models import (
    WordPressPostMapping,
    WordPressSiteCapability,
    WordPressSyncDispatch,
    WordPressSyncJob,
)
from icpe.integrations.wordpress_draft_adapter import (
    WordPressDraftAdapter,
    _endpoint_for_post_type,
)
from icpe.repositories.wp_sync import WordPressSyncRepository
from icpe.schemas.wordpress import WordPressDraftCreateRequest, WordPressDraftUpdateRequest
from icpe.security.auth import (
    TenantContext,
    get_authoritative_tenant_context,
    get_tenant_context,
)
from icpe.services.wp_wakeup import WordPressWakeupBus
from icpe.workers.wp_sync_worker import WordPressSyncWorker


async def _seed_publish_ready_project(
    db: AsyncSession,
    *,
    tenant_id: str,
    base_url: str = "https://wp-pub.example",
) -> dict[str, str]:
    uid = uuid.uuid4().hex[:8]
    db.add(Tenant(id=tenant_id, name=f"Tenant {tenant_id}", status="active"))
    await db.flush()

    site = Site(
        id=f"site_{uid}",
        tenant_id=tenant_id,
        name="Pub Site",
        domain="wp-pub.example",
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

    project = ContentProject(
        id=f"proj_{uid}",
        tenant_id=tenant_id,
        site_id=site.id,
        title="پروژه انتشار پیش‌نویس",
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
        title="مقاله تستی وردپرس",
        language="fa",
        blocks_json=[{"type": "core/paragraph", "content": "محتوای فارسی با نیم‌فاصله."}],
        serialized_html="<p>init</p>",
        word_count=5,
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
        slug="persian-wp-draft",
        robots_json={"index": True, "follow": True},
        focus_keyword="وردپرس",
        secondary_keywords_json=[],
        internal_links_json=[],
        external_links_json=[],
        schema_json={},
        rank_math_payload_json={},
        seo_score=92,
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
        "brief_id": brief.id,
        "article_id": article.id,
        "seo_id": seo.id,
    }


@pytest.mark.asyncio
async def test_idempotent_draft_create_and_worker_execution(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    ids = await _seed_publish_ready_project(db_session, tenant_id="tenant-wp-create")
    headers_editor = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1", "X-Role": "editor"}
    headers_viewer = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "viewer-1", "X-Role": "viewer"}
    headers_other = {"X-Tenant-Id": "tenant-other", "X-Dev-User": "owner-2", "X-Role": "owner"}

    # Confirm role enforcement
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

    assert (
        await api_client.post(
            f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
            headers=headers_viewer,
            json={"confirm_draft_only": True},
        )
    ).status_code == 403

    assert (
        await api_client.post(
            f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
            headers=headers_editor,
            json={"confirm_draft_only": False},
        )
    ).status_code == 422

    # Cross-tenant isolation -> 404
    assert (
        await api_client.post(
            f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
            headers=headers_other,
            json={"confirm_draft_only": True},
        )
    ).status_code == 404

    # Enqueue create_draft (202 Accepted)
    resp1 = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers_editor,
        json={"confirm_draft_only": True},
    )
    assert resp1.status_code == 202
    job_id = resp1.json()["id"]
    assert resp1.json()["requested_status"] == "draft"
    assert resp1.json()["status"] == "queued"

    # Idempotent repeat returns the exact same job_id without duplicating
    resp2 = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers_editor,
        json={"confirm_draft_only": True},
    )
    assert resp2.status_code == 202
    assert resp2.json()["id"] == job_id

    # Execute worker against mocked WordPress REST API
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="worker-test-1")

    sent_payloads: list[dict[str, object]] = []
    with respx.mock(assert_all_called=False) as mock:

        def _handle_create(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            sent_payloads.append(payload)
            return httpx.Response(
                201,
                json={
                    "id": 777,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "link": "https://wp-pub.example/?p=777&preview=true",
                    "slug": "persian-wp-draft",
                    "title": {"raw": payload["title"]},
                    "content": {"raw": payload["content"]},
                },
            )

        mock.post("https://wp-pub.example/wp-json/wp/v2/posts").mock(side_effect=_handle_create)
        mock.get("https://wp-pub.example/wp-json/wp/v2/posts/777").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 777,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "link": "https://wp-pub.example/?p=777&preview=true",
                    "slug": "persian-wp-draft",
                    "title": {"raw": "مقاله تستی وردپرس"},
                    "content": {
                        "raw": (
                            "<!-- wp:paragraph -->\n"
                            "<p>محتوای فارسی با نیم\u200cفاصله.</p>\n"
                            "<!-- /wp:paragraph -->"
                        )
                    },
                },
            )
        )
        processed = await worker.poll_once()
        assert processed == 1

    # Verify strict draft-only payload & no correlation token in content/excerpt
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["status"] == "draft"
    assert "excerpt" not in sent_payloads[0]
    assert resp1.json()["idempotency_key"] not in str(sent_payloads[0]["content"])

    # Verify mapping, job, and events via API
    map_resp = await api_client.get(
        f"/api/v1/projects/{ids['project_id']}/wordpress/mapping",
        headers=headers_viewer,
    )
    assert map_resp.status_code == 200
    assert map_resp.json()["wp_post_id"] == "777"
    assert map_resp.json()["requested_status"] == "draft"
    assert map_resp.json()["remote_status"] == "draft"

    job_resp = await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers_viewer)
    assert job_resp.status_code == 200
    assert job_resp.json()["status"] == "partial_failure"
    assert map_resp.json()["sync_status"] == "partial_seo_failed"
    assert len(job_resp.json()["events"]) >= 3

    # Creating a second draft when mapping already exists -> 409 Conflict
    dup_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers_editor,
        json={"confirm_draft_only": True},
    )
    assert dup_resp.status_code == 409


@pytest.mark.asyncio
async def test_first_write_timeout_enters_requires_attention_and_resolve(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    ids = await _seed_publish_ready_project(db_session, tenant_id="tenant-wp-timeout")
    headers_editor = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1"}

    enqueue_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers_editor,
        json={"confirm_draft_only": True},
    )
    assert enqueue_resp.status_code == 202
    job_id = enqueue_resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="worker-timeout")

    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://wp-pub.example/wp-json/wp/v2/posts").mock(
            side_effect=httpx.ReadTimeout("timed out")
        )
        assert await worker.poll_once() == 1
        # Must NOT blindly retry after requires_attention
        assert await worker.poll_once() == 0

    job_resp = await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers_editor)
    assert job_resp.status_code == 200
    assert job_resp.json()["status"] == "requires_attention"
    assert job_resp.json()["error_code"] == "unknown_create_outcome"
    assert job_resp.json()["attempt_count"] == 1

    # Resolve by attaching existing remote draft (verified via context=edit)
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://wp-pub.example/wp-json/wp/v2/posts/888").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 888,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:15:00",
                    "link": "https://wp-pub.example/?p=888&preview=true",
                    "slug": "persian-wp-draft",
                    "title": {"raw": "مقاله تستی وردپرس"},
                    "content": {"raw": "<p>draft</p>"},
                },
            )
        )
        resolve_resp = await api_client.post(
            f"/api/v1/wordpress/jobs/{job_id}/resolve",
            headers=headers_editor,
            json={"action": "attach_existing", "wp_post_id": "888", "note": "Verified in WP admin"},
        )
    assert resolve_resp.status_code == 200
    assert resolve_resp.json()["status"] == "completed"
    assert resolve_resp.json()["wp_post_id"] == "888"


@pytest.mark.asyncio
async def test_update_draft_omits_status_detects_drift_and_verifies_readback(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    ids = await _seed_publish_ready_project(db_session, tenant_id="tenant-wp-update")
    headers_editor = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1"}

    # Seed an existing draft mapping at article v1
    db_session.add(
        WordPressPostMapping(
            id="wpm_upd_1",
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
            remote_modified_gmt="2026-12-06T10:00:00",
            sync_status="draft_created",
        )
    )
    await db_session.commit()

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="worker-upd")

    # 1. Remote post is externally published -> update must be blocked (requires_attention)
    upd_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts/update",
        headers=headers_editor,
        json={"expected_wp_post_id": "901", "confirm_draft_only": True},
    )
    assert upd_resp.status_code == 202
    blocked_job_id = upd_resp.json()["id"]

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://wp-pub.example/wp-json/wp/v2/posts/901").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 901,
                    "status": "publish",
                    "modified_gmt": "2026-12-06T10:00:00",
                    "title": {"raw": "مقاله تستی وردپرس"},
                    "content": {"raw": "<p>x</p>"},
                },
            )
        )
        assert await worker.poll_once() == 1

    blocked_job = (
        await api_client.get(f"/api/v1/wordpress/jobs/{blocked_job_id}", headers=headers_editor)
    ).json()
    assert blocked_job["status"] == "requires_attention"
    assert blocked_job["error_code"] == "remote_state_mismatch"

    # Resolve so we can test valid update_draft omitting `status` + post-update read-back
    await api_client.post(
        f"/api/v1/wordpress/jobs/{blocked_job_id}/resolve",
        headers=headers_editor,
        json={"action": "confirm_no_remote_draft", "note": "Reverted back to draft in WP"},
    )

    # Demote v1 handoff flag before approving article v2 + SEO v2
    art_v1 = (
        await db_session.execute(select(Article).where(Article.id == ids["article_id"]))
    ).scalar_one()
    art_v1.ready_for_handoff = False
    await db_session.flush()

    art_v2 = Article(
        id=f"art_v2_{uuid.uuid4().hex[:6]}",
        tenant_id=ids["tenant_id"],
        project_id=ids["project_id"],
        site_id=ids["site_id"],
        brief_id=ids["brief_id"],
        version=2,
        status="approved",
        ready_for_handoff=True,
        title="مقاله به‌روزرسانی‌شده",
        language="fa",
        blocks_json=[{"type": "core/paragraph", "content": "متن جدید"}],
        serialized_html="<p>متن جدید</p>",
        word_count=2,
        cost_basis="unknown",
    )
    db_session.add(art_v2)
    await db_session.flush()

    seo_v2 = ArticleSeoEnrichment(
        id=f"seo_v2_{uuid.uuid4().hex[:6]}",
        tenant_id=ids["tenant_id"],
        project_id=ids["project_id"],
        site_id=ids["site_id"],
        article_id=art_v2.id,
        version=1,
        status="approved",
        ready_for_handoff=True,
        seo_title="عنوان سئو جدید",
        meta_description="توضیحات متا",
        slug="persian-wp-draft-v2",
        robots_json={"index": True, "follow": True},
        focus_keyword="وردپرس",
        secondary_keywords_json=[],
        internal_links_json=[],
        external_links_json=[],
        schema_json={},
        rank_math_payload_json={},
        seo_score=95,
        validation_results_json=[],
        validation_passed=True,
        cost_basis="unknown",
    )
    db_session.add(seo_v2)
    await db_session.flush()

    proj = (
        await db_session.execute(
            select(ContentProject).where(ContentProject.id == ids["project_id"])
        )
    ).scalar_one()
    proj.approved_article_id = art_v2.id
    proj.approved_seo_enrichment_id = seo_v2.id
    await db_session.commit()

    upd_resp2 = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts/update",
        headers=headers_editor,
        json={"expected_wp_post_id": "901", "confirm_draft_only": True},
    )
    assert upd_resp2.status_code == 202
    ok_job_id = upd_resp2.json()["id"]

    update_payloads: list[dict[str, object]] = []
    with respx.mock(assert_all_called=False) as mock:
        get_calls = 0

        def _handle_get(request: httpx.Request) -> httpx.Response:
            nonlocal get_calls
            get_calls += 1
            if get_calls == 1:
                return httpx.Response(
                    200,
                    json={
                        "id": 901,
                        "status": "draft",
                        "modified_gmt": "2026-12-06T10:00:00",
                        "title": {"raw": "مقاله تستی وردپرس"},
                        "content": {"raw": "<p>old</p>"},
                    },
                )
            return httpx.Response(
                200,
                json={
                    "id": 901,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:30:00",
                    "title": {"raw": "مقاله به‌روزرسانی‌شده"},
                    "content": {
                        "raw": "<!-- wp:paragraph -->\n<p>متن جدید</p>\n<!-- /wp:paragraph -->"
                    },
                },
            )

        def _handle_post(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            update_payloads.append(payload)
            return httpx.Response(
                200,
                json={
                    "id": 901,
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:30:00",
                    "title": {"raw": payload["title"]},
                    "content": {"raw": payload["content"]},
                },
            )

        mock.get("https://wp-pub.example/wp-json/wp/v2/posts/901").mock(side_effect=_handle_get)
        mock.post("https://wp-pub.example/wp-json/wp/v2/posts/901").mock(side_effect=_handle_post)
        assert await worker.poll_once() == 1

    assert len(update_payloads) == 1
    assert "status" not in update_payloads[0]
    ok_job = (
        await api_client.get(f"/api/v1/wordpress/jobs/{ok_job_id}", headers=headers_editor)
    ).json()
    assert ok_job["status"] == "partial_failure"


@pytest.mark.asyncio
async def test_lease_reclaim_fencing_token_and_untrusted_redis_hint(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    ids = await _seed_publish_ready_project(db_session, tenant_id="tenant-wp-fence")
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = WordPressSyncRepository()

    async with open_tenant_session(ids["tenant_id"], session_factory=factory) as s:
        job = await repo.create_job_with_dispatch(
            s,
            tenant_id=ids["tenant_id"],
            site_id=ids["site_id"],
            project_id=ids["project_id"],
            article_id=ids["article_id"],
            article_version=1,
            seo_enrichment_id=ids["seo_id"],
            seo_version=1,
            idempotency_key="ikey_fence_1",
            job_type="create_draft",
            approved_by="owner-1",
        )
        await s.commit()

    # Untrusted Redis hint with wrong tenant_id must fail to claim
    assert WordPressWakeupBus.parse_wakeup_payload('{"job_id":"x","tenant_id":"t"}') == ("x", "t")
    async with open_tenant_session("wrong-tenant", session_factory=factory) as s_wrong:
        assert (
            await repo.claim_job_for_tenant(
                s_wrong,
                tenant_id="wrong-tenant",
                job_id=job.id,
                worker_id="w-bad",
            )
            is None
        )

    # Worker 1 claims with fencing_token=1 and expired lease
    expired_now = datetime.now(UTC) - timedelta(minutes=10)
    async with open_tenant_session(ids["tenant_id"], session_factory=factory) as s1:
        c1 = await repo.claim_job_for_tenant(
            s1,
            tenant_id=ids["tenant_id"],
            job_id=job.id,
            worker_id="w-1",
            lease_seconds=10,
            now=expired_now,
        )
        assert c1 is not None
        assert c1.fencing_token == 1
        await s1.commit()

    # Worker 2 reclaims expired lease with fencing_token=2
    async with open_tenant_session(ids["tenant_id"], session_factory=factory) as s2:
        c2 = await repo.claim_job_for_tenant(
            s2,
            tenant_id=ids["tenant_id"],
            job_id=job.id,
            worker_id="w-2",
            lease_seconds=120,
        )
        assert c2 is not None
        assert c2.fencing_token == 2
        assert await repo.renew_lease(
            s2,
            tenant_id=ids["tenant_id"],
            job_id=job.id,
            worker_id="w-2",
            fencing_token=2,
        )
        await s2.commit()

    # Stale Worker 1 (fencing_token=1) cannot transition the reclaimed job
    async with open_tenant_session(ids["tenant_id"], session_factory=factory) as s_stale:
        stale_ok = await repo.transition_job(
            s_stale,
            tenant_id=ids["tenant_id"],
            job_id=job.id,
            fencing_token=1,
            new_status="failed",
            dispatch_status="done",
            step="stale_attempt",
        )
        assert stale_ok is False
        await s_stale.rollback()

    # Dispatch row remains synchronized at 'running'
    disp = (
        await db_session.execute(
            select(WordPressSyncDispatch).where(WordPressSyncDispatch.job_id == job.id)
        )
    ).scalar_one()
    assert disp.status == "running"
    _ = WordPressSyncJob  # keep import used


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("non_draft", "remote_state_mismatch"),
        ("missing", "create_verification_failed"),
        ("readback_timeout", "create_verification_failed"),
    ],
)
async def test_create_draft_post_create_readback_failures_enter_requires_attention(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
    scenario: str,
    expected_code: str,
) -> None:
    ids = await _seed_publish_ready_project(db_session, tenant_id=f"tenant-f1-{scenario}")
    headers_editor = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1"}

    enqueue_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers_editor,
        json={"confirm_draft_only": True},
    )
    assert enqueue_resp.status_code == 202
    job_id = enqueue_resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id=f"w-f1-{scenario}")

    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://wp-pub.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 501,
                    "type": "post",
                    "status": "draft",
                    "title": {"raw": "t"},
                    "content": {"raw": "c"},
                },
            )
        )
        if scenario == "non_draft":
            mock.get("https://wp-pub.example/wp-json/wp/v2/posts/501").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "id": 501,
                        "type": "post",
                        "status": "publish",
                        "title": {"raw": "t"},
                        "content": {"raw": "c"},
                    },
                )
            )
        elif scenario == "missing":
            mock.get("https://wp-pub.example/wp-json/wp/v2/posts/501").mock(
                return_value=httpx.Response(404, json={"code": "rest_post_invalid_id"})
            )
        else:
            mock.get("https://wp-pub.example/wp-json/wp/v2/posts/501").mock(
                side_effect=httpx.ReadTimeout("readback timeout")
            )

        assert await worker.poll_once() == 1
        assert await worker.poll_once() == 0

    job_data = (
        await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers_editor)
    ).json()
    assert job_data["status"] == "requires_attention"
    assert job_data["error_code"] == expected_code
    assert (
        await api_client.get(
            f"/api/v1/projects/{ids['project_id']}/wordpress/mapping", headers=headers_editor
        )
    ).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mismatch_kind", "expected_code"),
    [
        ("wrong_content", "post_update_verification_failed"),
        ("wrong_version", "post_update_verification_failed"),
        ("non_draft", "remote_state_mismatch"),
    ],
)
async def test_update_draft_readback_rejects_content_version_and_status_mismatch(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
    mismatch_kind: str,
    expected_code: str,
) -> None:
    ids = await _seed_publish_ready_project(db_session, tenant_id=f"tenant-f2-{mismatch_kind}")
    headers_editor = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1"}

    db_session.add(
        WordPressSiteCapability(
            id=f"wpc_{mismatch_kind}",
            tenant_id=ids["tenant_id"],
            site_id=ids["site_id"],
            rest_api_available=True,
            gutenberg_supported=True,
            post_types_json=[],
            categories_json=[],
            tags_json=[],
            media_upload_supported=False,
            rankmath_detected=False,
            rankmath_advertised_mode="none",
            rankmath_write_verified=False,
            icpe_correlation_meta_advertised=True,
            icpe_correlation_meta_verified=True,
        )
    )
    db_session.add(
        WordPressPostMapping(
            id=f"wpm_{mismatch_kind}",
            tenant_id=ids["tenant_id"],
            site_id=ids["site_id"],
            project_id=ids["project_id"],
            article_id=ids["article_id"],
            article_version=1,
            seo_enrichment_id=ids["seo_id"],
            seo_version=1,
            wp_post_id="601",
            wp_post_type="post",
            requested_status="draft",
            remote_status="draft",
            remote_modified_gmt="2026-12-06T10:00:00",
            sync_status="draft_created",
        )
    )
    await db_session.commit()

    upd_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts/update",
        headers=headers_editor,
        json={"expected_wp_post_id": "601", "confirm_draft_only": True},
    )
    assert upd_resp.status_code == 202
    job_id = upd_resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id=f"w-f2-{mismatch_kind}")

    expected_content = (
        "<!-- wp:paragraph -->\n<p>محتوای فارسی با نیم\u200cفاصله.</p>\n<!-- /wp:paragraph -->"
    )
    with respx.mock(assert_all_called=False) as mock:
        calls = 0

        def _get_handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(
                    200,
                    json={
                        "id": 601,
                        "type": "post",
                        "status": "draft",
                        "modified_gmt": "2026-12-06T10:00:00",
                        "title": {"raw": "مقاله تستی وردپرس"},
                        "content": {"raw": "<p>old</p>"},
                    },
                )
            return httpx.Response(
                200,
                json={
                    "id": 601,
                    "type": "post",
                    "status": "publish" if mismatch_kind == "non_draft" else "draft",
                    "modified_gmt": "2026-12-06T10:05:00",
                    "title": {"raw": "مقاله تستی وردپرس"},
                    "content": {
                        "raw": (
                            "<p>tampered</p>"
                            if mismatch_kind == "wrong_content"
                            else expected_content
                        )
                    },
                    "meta": {
                        "_icpe_article_version": 999 if mismatch_kind == "wrong_version" else 1
                    },
                },
            )

        mock.get("https://wp-pub.example/wp-json/wp/v2/posts/601").mock(side_effect=_get_handler)
        mock.post("https://wp-pub.example/wp-json/wp/v2/posts/601").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 601,
                    "type": "post",
                    "status": "draft",
                    "title": {"raw": "مقاله تستی وردپرس"},
                    "content": {"raw": expected_content},
                },
            )
        )
        assert await worker.poll_once() == 1

    job_data = (
        await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers_editor)
    ).json()
    assert job_data["status"] == "requires_attention"
    assert job_data["error_code"] == expected_code


@pytest.mark.asyncio
@pytest.mark.parametrize("writable", [True, False])
async def test_correlation_meta_verification_lifecycle(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
    writable: bool,
) -> None:
    ids = await _seed_publish_ready_project(db_session, tenant_id=f"tenant-f3-{int(writable)}")
    headers_editor = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1"}

    db_session.add(
        WordPressSiteCapability(
            id=f"wpc_f3_{int(writable)}",
            tenant_id=ids["tenant_id"],
            site_id=ids["site_id"],
            rest_api_available=True,
            gutenberg_supported=True,
            post_types_json=[],
            categories_json=[],
            tags_json=[],
            media_upload_supported=False,
            rankmath_detected=False,
            rankmath_advertised_mode="none",
            rankmath_write_verified=False,
            icpe_correlation_meta_advertised=True,
            icpe_correlation_meta_verified=False,
        )
    )
    await db_session.commit()

    resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers_editor,
        json={"confirm_draft_only": True},
    )
    assert resp.status_code == 202
    ikey = resp.json()["idempotency_key"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id=f"w-f3-{int(writable)}")

    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://wp-pub.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 701,
                    "type": "post",
                    "status": "draft",
                    "title": {"raw": "t"},
                    "content": {"raw": "c"},
                },
            )
        )
        meta_out = {"_icpe_idempotency_key": ikey, "_icpe_article_version": 1} if writable else {}
        mock.get("https://wp-pub.example/wp-json/wp/v2/posts/701").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 701,
                    "type": "post",
                    "status": "draft",
                    "modified_gmt": "2026-12-06T12:00:00",
                    "title": {"raw": "مقاله تستی وردپرس"},
                    "content": {"raw": "<p>ok</p>"},
                    "meta": meta_out,
                },
            )
        )
        assert await worker.poll_once() == 1

    cap_resp = await api_client.get(
        f"/api/v1/sites/{ids['site_id']}/wordpress/capabilities", headers=headers_editor
    )
    assert cap_resp.status_code == 200
    assert cap_resp.json()["icpe_correlation_meta_verified"] is writable


@pytest.mark.asyncio
async def test_manual_attach_existing_verifies_remote_draft_and_rejects_invalid(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    ids = await _seed_publish_ready_project(db_session, tenant_id="tenant-f4-attach")
    headers_editor = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1"}

    enqueue_resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers_editor,
        json={"confirm_draft_only": True},
    )
    job_id = enqueue_resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="w-f4")
    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://wp-pub.example/wp-json/wp/v2/posts").mock(
            side_effect=httpx.ReadTimeout("timeout")
        )
        assert await worker.poll_once() == 1

    # Non-numeric / path-traversal post ID -> 422
    assert (
        await api_client.post(
            f"/api/v1/wordpress/jobs/{job_id}/resolve",
            headers=headers_editor,
            json={"action": "attach_existing", "wp_post_id": "888/../../users"},
        )
    ).status_code == 422

    with respx.mock(assert_all_called=False) as mock:
        # 1. Missing post -> 404
        mock.get("https://wp-pub.example/wp-json/wp/v2/posts/991").mock(
            return_value=httpx.Response(404)
        )
        assert (
            await api_client.post(
                f"/api/v1/wordpress/jobs/{job_id}/resolve",
                headers=headers_editor,
                json={"action": "attach_existing", "wp_post_id": "991"},
            )
        ).status_code == 404

        # 2. Published post -> 409
        mock.get("https://wp-pub.example/wp-json/wp/v2/posts/992").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 992,
                    "type": "post",
                    "status": "publish",
                    "title": {"raw": "t"},
                    "content": {"raw": "c"},
                },
            )
        )
        assert (
            await api_client.post(
                f"/api/v1/wordpress/jobs/{job_id}/resolve",
                headers=headers_editor,
                json={"action": "attach_existing", "wp_post_id": "992"},
            )
        ).status_code == 409

        # 3. Wrong post type -> 409
        mock.get("https://wp-pub.example/wp-json/wp/v2/posts/993").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 993,
                    "type": "page",
                    "status": "draft",
                    "title": {"raw": "t"},
                    "content": {"raw": "c"},
                },
            )
        )
        assert (
            await api_client.post(
                f"/api/v1/wordpress/jobs/{job_id}/resolve",
                headers=headers_editor,
                json={"action": "attach_existing", "wp_post_id": "993"},
            )
        ).status_code == 409

        # 4. Network failure -> 502
        mock.get("https://wp-pub.example/wp-json/wp/v2/posts/994").mock(
            side_effect=httpx.ReadTimeout("timeout")
        )
        assert (
            await api_client.post(
                f"/api/v1/wordpress/jobs/{job_id}/resolve",
                headers=headers_editor,
                json={"action": "attach_existing", "wp_post_id": "994"},
            )
        ).status_code == 502

        # Job must still be in requires_attention with no mapping
        assert (
            await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers_editor)
        ).json()["status"] == "requires_attention"
        assert (
            await api_client.get(
                f"/api/v1/projects/{ids['project_id']}/wordpress/mapping", headers=headers_editor
            )
        ).status_code == 404

    # Finding 5: wp_post_type is no longer accepted on draft request schemas
    assert "wp_post_type" not in WordPressDraftCreateRequest.model_fields
    assert "wp_post_type" not in WordPressDraftUpdateRequest.model_fields


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_mode", ["timeout", "http_500", "http_401"])
async def test_correlation_lookup_failure_fails_closed_without_create_post(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
    failure_mode: str,
) -> None:
    ids = await _seed_publish_ready_project(db_session, tenant_id=f"tenant-clf-{failure_mode}")
    headers_editor = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1"}

    db_session.add(
        WordPressSiteCapability(
            id=f"wpc_clf_{failure_mode}",
            tenant_id=ids["tenant_id"],
            site_id=ids["site_id"],
            rest_api_available=True,
            gutenberg_supported=True,
            post_types_json=[],
            categories_json=[],
            tags_json=[],
            media_upload_supported=False,
            rankmath_detected=False,
            rankmath_advertised_mode="none",
            rankmath_write_verified=False,
            icpe_correlation_meta_advertised=True,
            icpe_correlation_meta_verified=True,
        )
    )
    await db_session.commit()

    resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers_editor,
        json={"confirm_draft_only": True},
    )
    assert resp.status_code == 202
    job_id = resp.json()["id"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id=f"w-clf-{failure_mode}")

    create_post_calls = 0
    with respx.mock(assert_all_called=False) as mock:
        if failure_mode == "timeout":
            mock.get("https://wp-pub.example/wp-json/wp/v2/posts").mock(
                side_effect=httpx.ReadTimeout("lookup timeout")
            )
        elif failure_mode == "http_500":
            mock.get("https://wp-pub.example/wp-json/wp/v2/posts").mock(
                return_value=httpx.Response(500, json={"error": "server error"})
            )
        else:
            mock.get("https://wp-pub.example/wp-json/wp/v2/posts").mock(
                return_value=httpx.Response(401, json={"code": "rest_forbidden"})
            )

        def _fail_if_called(request: httpx.Request) -> httpx.Response:
            nonlocal create_post_calls
            create_post_calls += 1
            return httpx.Response(201, json={"id": 999})

        mock.post("https://wp-pub.example/wp-json/wp/v2/posts").mock(side_effect=_fail_if_called)
        assert await worker.poll_once() == 1

    assert create_post_calls == 0
    job_data = (
        await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers_editor)
    ).json()
    assert job_data["status"] == "requires_attention"
    assert job_data["error_code"] == "correlation_lookup_failed"


@pytest.mark.asyncio
async def test_correlation_lookup_paginates_past_page_one_and_fails_closed_on_incomplete(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    ids = await _seed_publish_ready_project(db_session, tenant_id="tenant-page2")
    headers_editor = {"X-Tenant-Id": ids["tenant_id"], "X-Dev-User": "editor-1"}

    db_session.add(
        WordPressSiteCapability(
            id="wpc_page2",
            tenant_id=ids["tenant_id"],
            site_id=ids["site_id"],
            rest_api_available=True,
            gutenberg_supported=True,
            post_types_json=[],
            categories_json=[],
            tags_json=[],
            media_upload_supported=False,
            rankmath_detected=False,
            rankmath_advertised_mode="none",
            rankmath_write_verified=False,
            icpe_correlation_meta_advertised=True,
            icpe_correlation_meta_verified=True,
        )
    )
    await db_session.commit()

    resp = await api_client.post(
        f"/api/v1/projects/{ids['project_id']}/wordpress/drafts",
        headers=headers_editor,
        json={"confirm_draft_only": True},
    )
    assert resp.status_code == 202
    job_id = resp.json()["id"]
    ikey = resp.json()["idempotency_key"]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = WordPressSyncWorker(session_factory=factory, worker_id="w-page2")

    create_post_calls = 0
    with respx.mock(assert_all_called=False) as mock:

        def _paged_get(request: httpx.Request) -> httpx.Response:
            page = request.url.params.get("page", "1")
            if page == "1":
                return httpx.Response(
                    200,
                    headers={"X-WP-TotalPages": "2"},
                    json=[
                        {
                            "id": 100 + i,
                            "type": "post",
                            "status": "draft",
                            "title": {"raw": f"other-{i}"},
                            "content": {"raw": "<p>other</p>"},
                            "meta": {"_icpe_idempotency_key": f"other-{i}"},
                        }
                        for i in range(25)
                    ],
                )
            return httpx.Response(
                200,
                headers={"X-WP-TotalPages": "2"},
                json=[
                    {
                        "id": 777,
                        "type": "post",
                        "status": "draft",
                        "modified_gmt": "2026-12-06T12:00:00",
                        "link": "https://wp-pub.example/?p=777&preview=true",
                        "slug": "persian-wp-draft",
                        "title": {"raw": "مقاله تستی وردپرس"},
                        "content": {"raw": "<p>recovered</p>"},
                        "meta": {"_icpe_idempotency_key": ikey, "_icpe_article_version": 1},
                    }
                ],
            )

        def _fail_create(request: httpx.Request) -> httpx.Response:
            nonlocal create_post_calls
            create_post_calls += 1
            return httpx.Response(201, json={"id": 999})

        mock.get("https://wp-pub.example/wp-json/wp/v2/posts").mock(side_effect=_paged_get)
        mock.post("https://wp-pub.example/wp-json/wp/v2/posts").mock(side_effect=_fail_create)
        assert await worker.poll_once() == 1

    assert create_post_calls == 0
    job_data = (
        await api_client.get(f"/api/v1/wordpress/jobs/{job_id}", headers=headers_editor)
    ).json()
    assert job_data["status"] == "partial_failure"
    assert job_data["wp_post_id"] == "777"

    # Direct adapter test: page 2 failure or exceeding max_pages fails closed (never returns None)
    adapter = WordPressDraftAdapter(
        base_url="https://wp-pub.example", username="wp-bot", app_password="pw"
    )
    with respx.mock(assert_all_called=False) as mock:

        def _broken_page2(request: httpx.Request) -> httpx.Response:
            if request.url.params.get("page") == "1":
                return httpx.Response(200, headers={"X-WP-TotalPages": "2"}, json=[])
            return httpx.Response(500)

        mock.get("https://wp-pub.example/wp-json/wp/v2/posts").mock(side_effect=_broken_page2)
        with pytest.raises(httpx.HTTPStatusError):
            await adapter.find_draft_by_correlation_meta(idempotency_key=ikey)

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://wp-pub.example/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, headers={"X-WP-TotalPages": "5"}, json=[])
        )
        with pytest.raises(ValueError, match="search incomplete"):
            await adapter.find_draft_by_correlation_meta(idempotency_key=ikey, max_pages=2)


def test_endpoint_for_post_type_restricts_to_standard_posts() -> None:
    assert _endpoint_for_post_type("post") == "posts"
    assert _endpoint_for_post_type("posts") == "posts"

    for invalid in (
        "page",
        "pages",
        "custom_type",
        "posts/../../users",
        "post%2f..%2fusers",
        "post?x=1",
        "",
    ):
        with pytest.raises(ValueError, match="Unsupported WordPress post type"):
            _endpoint_for_post_type(invalid)
