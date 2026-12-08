"""CP05-PR3 tests: WordPress /wp/v2/media adapter, SSRF, SHA-256 dedup, read-back, and preflight."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from icpe.db.media_models import (
    MediaAsset,
    MediaAuditEvent,
    WordPressMediaMapping,
    WordPressMediaObject,
    WordPressMediaSyncDispatch,
    WordPressMediaSyncJob,
)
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
    WordPressSiteCapability,
    WordPressSyncDispatch,
    WordPressSyncJob,
)
from icpe.integrations.object_storage import ObjectStorageError
from icpe.integrations.wordpress_media_adapter import (
    WordPressMediaAdapter,
    _sanitize_upload_filename,
)
from icpe.repositories.wp_media import WordPressMediaRepository
from icpe.schemas.articles import ImageBlock, ParagraphBlock
from icpe.security.network import SSRFError
from icpe.services.gutenberg import (
    ResolvedMediaAsset,
    serialize_gutenberg_blocks,
    serialize_raw_gutenberg_blocks,
    validate_gutenberg_html,
)
from icpe.services.wp_wakeup import WordPressWakeupBus
from icpe.workers.wp_media_sync_worker import WordPressMediaSyncWorker
from icpe.workers.wp_sync_worker import WordPressSyncWorker


class _InMemoryStorage:
    def __init__(self, objects: dict[tuple[str, str], bytes] | None = None) -> None:
        self.objects: dict[tuple[str, str], bytes] = dict(objects or {})

    async def put_bytes(
        self, *, bucket: str, object_key: str, data: bytes, content_type: str
    ) -> int:
        self.objects[(bucket, object_key)] = data
        return len(data)

    async def get_bytes(self, *, bucket: str, object_key: str) -> bytes:
        key = (bucket, object_key)
        if key not in self.objects:
            raise ObjectStorageError(f"Missing object {object_key}")
        return self.objects[key]

    async def delete_object(self, *, bucket: str, object_key: str) -> None:
        self.objects.pop((bucket, object_key), None)

    async def object_exists(self, *, bucket: str, object_key: str) -> bool:
        return (bucket, object_key) in self.objects

    async def presign_get(self, *, bucket: str, object_key: str, ttl_seconds: int = 300) -> str:
        return f"https://minio.local/{bucket}/{object_key}?ttl={ttl_seconds}"


class _NoopWakeupBus(WordPressWakeupBus):
    def __init__(self) -> None:
        super().__init__(redis_url="redis://localhost:6379/0")
        self.published: list[tuple[str, str]] = []

    async def publish_wakeup(self, *, job_id: str, tenant_id: str) -> bool:
        self.published.append((job_id, tenant_id))
        return True


def test_wp_media_adapter_filename_sanitization_and_id_validation() -> None:
    assert (
        _sanitize_upload_filename("../../etc/passwd.jpg", content_type="image/jpeg") == "passwd.jpg"
    )
    assert (
        _sanitize_upload_filename('bad"\r\nfile.webp', content_type="image/webp") == "bad_file.webp"
    )
    assert _sanitize_upload_filename("...", content_type="image/webp") == "media.webp"


@pytest.mark.asyncio
async def test_wp_media_adapter_ssrf_blocks_private_targets_and_unsafe_source_url() -> None:
    adapter = WordPressMediaAdapter(
        base_url="http://169.254.169.254",
        username="bot",
        app_password="secret",
        icpe_env="development",
    )
    with pytest.raises(SSRFError):
        await adapter.upload_media(
            filename="hero.webp",
            content_type="image/webp",
            data=b"RIFF....WEBP",
        )

    prod_adapter = WordPressMediaAdapter(
        base_url="http://wp-media.example",
        username="bot",
        app_password="secret",
        icpe_env="production",
    )
    with pytest.raises(SSRFError):
        await prod_adapter.get_media_edit_context(wp_media_id="42")

    with pytest.raises(ValueError, match="Must be numeric"):
        await prod_adapter.get_media_edit_context(wp_media_id="42/../posts")


@pytest.mark.asyncio
async def test_wp_media_adapter_upload_and_readback_with_respx() -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.post("https://wp-media.example/wp-json/wp/v2/media").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 777,
                    "source_url": "https://wp-media.example/wp-content/uploads/hero.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                    "title": {"raw": "تصویر اصلی"},
                    "alt_text": "متن جایگزین",
                    "caption": {"raw": "توضیح"},
                },
            )
        )
        mock.get(
            "https://wp-media.example/wp-json/wp/v2/media/777",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 777,
                    "source_url": "https://wp-media.example/wp-content/uploads/hero.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                    "title": {"raw": "تصویر اصلی"},
                    "alt_text": "متن جایگزین",
                    "caption": {"raw": "توضیح"},
                },
            )
        )
        mock.get(
            "https://wp-media.example/wp-json/wp/v2/media/999",
            params={"context": "edit"},
        ).mock(return_value=httpx.Response(404, json={"code": "rest_post_invalid_id"}))

        async with httpx.AsyncClient() as client:
            adapter = WordPressMediaAdapter(
                base_url="https://wp-media.example",
                username="bot",
                app_password="secret",
                client=client,
                icpe_env="production",
            )
            uploaded = await adapter.upload_media(
                filename="hero.webp",
                content_type="image/webp",
                data=b"webp-bytes",
                title="تصویر اصلی",
                alt_text="متن جایگزین",
                caption="توضیح",
            )
            assert uploaded.wp_media_id == "777"
            assert uploaded.source_url == "https://wp-media.example/wp-content/uploads/hero.webp"

            verified = await adapter.get_media_edit_context(wp_media_id="777")
            assert verified is not None
            assert verified.wp_media_id == "777"
            assert verified.mime_type == "image/webp"

            missing = await adapter.get_media_edit_context(wp_media_id="999")
            assert missing is None


@pytest.mark.asyncio
async def test_wp_media_adapter_rejects_non_image_or_javascript_source_url() -> None:
    with respx.mock() as mock:
        mock.get(
            "https://wp-media.example/wp-json/wp/v2/media/88",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 88,
                    "source_url": "javascript:alert(1)",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        mock.get(
            "https://wp-media.example/wp-json/wp/v2/media/89",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 89,
                    "source_url": "https://wp-media.example/wp-content/uploads/doc.pdf",
                    "mime_type": "application/pdf",
                    "media_type": "file",
                },
            )
        )
        async with httpx.AsyncClient() as client:
            adapter = WordPressMediaAdapter(
                base_url="https://wp-media.example",
                username="bot",
                app_password="secret",
                client=client,
                icpe_env="production",
            )
            with pytest.raises(SSRFError):
                await adapter.get_media_edit_context(wp_media_id="88")
            with pytest.raises(ValueError, match="unexpected media_type"):
                await adapter.get_media_edit_context(wp_media_id="89")


def test_gutenberg_media_asset_id_resolution_and_required_guard() -> None:
    blocks = [
        ParagraphBlock(content="مقدمه مقاله"),
        ImageBlock(media_asset_id="med_1", alt="", caption=""),
        ImageBlock(src="https://cdn.example.com/ext.jpg", alt="خارجی", caption="توضیح"),
    ]
    # Preview mode without resolved_media keeps safe placeholder.
    preview_html = serialize_gutenberg_blocks(blocks, site_domain="example.com")
    assert 'data-media-asset-id="med_1"' in preview_html
    assert validate_gutenberg_html(preview_html) == []

    # Require resolved media fails when media_asset_id is missing from resolved_media.
    raw_dicts = [b.model_dump() for b in blocks]
    unresolved_res = serialize_raw_gutenberg_blocks(
        raw_dicts,
        site_domain="example.com",
        require_resolved_media=True,
    )
    assert any(e.code == "media_not_synced_to_wordpress" for e in unresolved_res.errors)

    # Resolved media serializes standard Gutenberg wp:image with wp-image-{id} & alt/caption.
    resolved = {
        "med_1": ResolvedMediaAsset(
            media_asset_id="med_1",
            wp_media_id="512",
            wp_source_url="https://example.com/wp-content/uploads/hero.webp",
            default_alt='متن "پیش‌فرض" <script>',
            default_caption="کپشن پیش‌فرض",
        )
    }
    resolved_res = serialize_raw_gutenberg_blocks(
        raw_dicts,
        site_domain="example.com",
        icpe_env="production",
        resolved_media=resolved,
        require_resolved_media=True,
    )
    assert resolved_res.errors == []
    assert '<!-- wp:image {"id":512,"sizeSlug":"large","linkDestination":"none"} -->' in (
        resolved_res.serialized_html
    )
    assert 'class="wp-image-512"' in resolved_res.serialized_html
    assert 'src="https://example.com/wp-content/uploads/hero.webp"' in resolved_res.serialized_html
    assert "&lt;script&gt;" in resolved_res.serialized_html
    assert "کپشن پیش‌فرض" in resolved_res.serialized_html
    assert 'src="https://cdn.example.com/ext.jpg"' in resolved_res.serialized_html
    assert validate_gutenberg_html(resolved_res.serialized_html) == []


async def _seed_media_site_and_asset(
    db: AsyncSession,
    *,
    tenant_id: str,
    base_url: str = "https://wp-media.example",
    media_upload_supported: bool = True,
    asset_status: str = "ready",
    raw_bytes: bytes = b"webp-canonical-bytes",
) -> dict[str, str]:
    uid = uuid.uuid4().hex[:8]
    db.add(Tenant(id=tenant_id, name=f"Tenant {tenant_id}", status="active"))
    await db.flush()

    site = Site(
        id=f"site_{uid}",
        tenant_id=tenant_id,
        name="Media Site",
        domain="wp-media.example",
        base_url=base_url,
        language="fa",
    )
    db.add(site)
    await db.flush()

    integration = SiteIntegration(
        id=f"int_{uid}",
        tenant_id=tenant_id,
        site_id=site.id,
        provider="wordpress",
        status="connected",
        config_json={"base_url": base_url, "username": "wp_bot", "verify_ssl": True},
        encrypted_credentials="",
    )
    db.add(integration)
    db.add(
        WordPressSiteCapability(
            id=f"wpc_{uid}",
            tenant_id=tenant_id,
            site_id=site.id,
            wp_version="6.7",
            rest_api_available=True,
            gutenberg_supported=True,
            media_upload_supported=media_upload_supported,
            rankmath_detected=True,
            rankmath_advertised_mode="rest_meta",
            rankmath_write_verified=True,
        )
    )
    asset_id = f"med_{uid}"
    sha_orig = hashlib.sha256(raw_bytes).hexdigest()
    web_key = f"tenants/{tenant_id}/assets/{asset_id}/web.webp"
    orig_key = f"tenants/{tenant_id}/assets/{asset_id}/original.jpg"
    asset = MediaAsset(
        id=asset_id,
        tenant_id=tenant_id,
        site_id=site.id,
        sha256_original=sha_orig,
        original_filename="hero.jpg",
        mime_type="image/jpeg",
        byte_size=len(raw_bytes),
        derived_byte_size=len(raw_bytes),
        width=1200,
        height=800,
        storage_bucket="icpe-media-test",
        original_object_key=orig_key,
        variants_json={"web": {"key": web_key, "bytes": len(raw_bytes), "mime_type": "image/webp"}},
        title="تصویر شاخص",
        alt_text="متن جایگزین فارسی",
        caption="توضیح تصویر",
        status=asset_status,
    )
    db.add(asset)
    await db.flush()
    return {
        "tenant_id": tenant_id,
        "site_id": site.id,
        "asset_id": asset.id,
        "web_key": web_key,
        "bucket": "icpe-media-test",
        "sha256": sha_orig,
    }


@pytest.mark.asyncio
async def test_wp_media_upload_worker_readback_dedup_and_preflight(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    tenant_id = f"t_media_{uuid.uuid4().hex[:8]}"
    web_bytes = b"webp-optimized-image-payload-v1"
    seeded = await _seed_media_site_and_asset(db_session, tenant_id=tenant_id, raw_bytes=web_bytes)
    await db_session.commit()

    storage = _InMemoryStorage({(seeded["bucket"], seeded["web_key"]): web_bytes})
    headers = {"X-Tenant-Id": tenant_id, "X-Dev-User": "editor@test.local"}

    # 1. Enqueue WordPress media upload via API
    resp = await api_client.post(
        f"/api/v1/sites/{seeded['site_id']}/media/{seeded['asset_id']}/wordpress-upload",
        headers=headers,
    )
    assert resp.status_code == 202
    job_data = resp.json()
    job_id = job_data["id"]
    assert job_data["status"] == "queued"

    # Idempotent re-enqueue returns same queued job
    resp_dup = await api_client.post(
        f"/api/v1/sites/{seeded['site_id']}/media/{seeded['asset_id']}/wordpress-upload",
        headers=headers,
    )
    assert resp_dup.status_code == 202
    assert resp_dup.json()["id"] == job_id

    # 2. Run WordPressMediaSyncWorker with respx POST + context=edit read-back
    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    with respx.mock(assert_all_called=True) as mock:
        post_route = mock.post("https://wp-media.example/wp-json/wp/v2/media").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 901,
                    "source_url": "https://wp-media.example/wp-content/uploads/hero.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        get_route = mock.get(
            "https://wp-media.example/wp-json/wp/v2/media/901",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 901,
                    "source_url": "https://wp-media.example/wp-content/uploads/hero.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )

        worker = WordPressMediaSyncWorker(
            storage=storage,
            session_factory=session_factory,
            wakeup_bus=_NoopWakeupBus(),
            adapter_factory=lambda **kw: WordPressMediaAdapter(**kw),
        )
        processed = await worker.poll_once()
        assert processed == 1
        assert post_route.call_count == 1
        assert get_route.call_count == 1

    # Verify job, mapping, and audit event
    job_resp = await api_client.get(f"/api/v1/wordpress/media-jobs/{job_id}", headers=headers)
    assert job_resp.status_code == 200
    assert job_resp.json()["status"] == "completed"
    assert job_resp.json()["wp_media_id"] == "901"

    mappings_resp = await api_client.get(
        f"/api/v1/sites/{seeded['site_id']}/wordpress/media-mappings",
        headers=headers,
    )
    assert mappings_resp.status_code == 200
    mappings = mappings_resp.json()
    assert len(mappings) == 1
    assert mappings[0]["sync_status"] == "synced"
    assert mappings[0]["wp_media_id"] == "901"
    assert mappings[0]["wp_source_url"] == "https://wp-media.example/wp-content/uploads/hero.webp"

    # 3. SHA-256 deduplication: second asset with identical web.webp bytes reuses wp_media_id=901
    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        uid2 = uuid.uuid4().hex[:8]
        asset2_id = f"med_{uid2}"
        web_key2 = f"tenants/{tenant_id}/assets/{asset2_id}/web.webp"
        tdb.add(
            MediaAsset(
                id=asset2_id,
                tenant_id=tenant_id,
                site_id=seeded["site_id"],
                sha256_original=hashlib.sha256(b"different-orig-same-web").hexdigest(),
                original_filename="hero2.png",
                mime_type="image/png",
                byte_size=100,
                derived_byte_size=len(web_bytes),
                width=1200,
                height=800,
                storage_bucket=seeded["bucket"],
                original_object_key=f"tenants/{tenant_id}/assets/{asset2_id}/original.png",
                variants_json={
                    "web": {"key": web_key2, "bytes": len(web_bytes), "mime_type": "image/webp"}
                },
                status="ready",
            )
        )
        await tdb.commit()
    storage.objects[(seeded["bucket"], web_key2)] = web_bytes

    resp2 = await api_client.post(
        f"/api/v1/sites/{seeded['site_id']}/media/{asset2_id}/wordpress-upload",
        headers=headers,
    )
    assert resp2.status_code == 202
    job2_id = resp2.json()["id"]

    # Worker completes without making any HTTP request to WordPress!
    with respx.mock(assert_all_called=False) as mock_none:
        processed2 = await worker.poll_once()
        assert processed2 == 1
        assert len(mock_none.calls) == 0

    job2_resp = await api_client.get(f"/api/v1/wordpress/media-jobs/{job2_id}", headers=headers)
    assert job2_resp.status_code == 200
    assert job2_resp.json()["status"] == "completed"
    assert job2_resp.json()["wp_media_id"] == "901"

    # Both Asset A and Asset B have their own independent mapping sharing the same object.
    mappings_after_resp = await api_client.get(
        f"/api/v1/sites/{seeded['site_id']}/wordpress/media-mappings",
        headers=headers,
    )
    assert mappings_after_resp.status_code == 200
    mappings_after = mappings_after_resp.json()
    assert len(mappings_after) == 2
    by_asset = {m["media_asset_id"]: m for m in mappings_after}
    assert by_asset[seeded["asset_id"]]["sync_status"] == "synced"
    assert by_asset[asset2_id]["sync_status"] == "synced"
    assert by_asset[asset2_id]["wp_media_id"] == "901"
    assert (
        by_asset[asset2_id]["wp_source_url"]
        == "https://wp-media.example/wp-content/uploads/hero.webp"
    )
    assert by_asset[asset2_id]["wp_media_object_id"] is not None
    assert (
        by_asset[asset2_id]["wp_media_object_id"]
        == by_asset[seeded["asset_id"]]["wp_media_object_id"]
    )

    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        events = (
            (
                await tdb.execute(
                    select(MediaAuditEvent).where(
                        MediaAuditEvent.tenant_id == tenant_id,
                        MediaAuditEvent.action == "wp_upload",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(events) == 2


@pytest.mark.asyncio
async def test_wp_media_ambiguous_timeout_requires_attention_and_resolve(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    tenant_id = f"t_attn_{uuid.uuid4().hex[:8]}"
    web_bytes = b"webp-timeout-bytes"
    seeded = await _seed_media_site_and_asset(db_session, tenant_id=tenant_id, raw_bytes=web_bytes)
    await db_session.commit()

    storage = _InMemoryStorage({(seeded["bucket"], seeded["web_key"]): web_bytes})
    headers = {"X-Tenant-Id": tenant_id, "X-Dev-User": "editor@test.local"}

    resp = await api_client.post(
        f"/api/v1/sites/{seeded['site_id']}/media/{seeded['asset_id']}/wordpress-upload",
        headers=headers,
    )
    assert resp.status_code == 202
    job_id = resp.json()["id"]

    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("https://wp-media.example/wp-json/wp/v2/media").mock(
            side_effect=httpx.ReadTimeout("timed out after upload")
        )
        worker = WordPressMediaSyncWorker(
            storage=storage,
            session_factory=session_factory,
            wakeup_bus=_NoopWakeupBus(),
            adapter_factory=lambda **kw: WordPressMediaAdapter(**kw),
        )
        assert await worker.poll_once() == 1

    job_resp = await api_client.get(f"/api/v1/wordpress/media-jobs/{job_id}", headers=headers)
    assert job_resp.json()["status"] == "requires_attention"
    assert job_resp.json()["error_code"] == "unknown_media_upload_outcome"

    # Retrying a requires_attention job is forbidden (409)
    retry_resp = await api_client.post(
        f"/api/v1/wordpress/media-jobs/{job_id}/retry", headers=headers
    )
    assert retry_resp.status_code == 409

    mappings_resp = await api_client.get(
        f"/api/v1/sites/{seeded['site_id']}/wordpress/media-mappings",
        headers=headers,
    )
    mapping_id = mappings_resp.json()[0]["id"]
    assert mappings_resp.json()[0]["sync_status"] == "requires_attention"

    # Cross-tenant isolation check on resolve
    other_headers = {"X-Tenant-Id": "t_other", "X-Dev-User": "other@test.local"}
    cross_resp = await api_client.post(
        f"/api/v1/wordpress/media-mappings/{mapping_id}/resolve",
        headers=other_headers,
        json={"action": "confirm_no_remote_media"},
    )
    assert cross_resp.status_code == 404

    # Resolve by attaching verified remote WP media ID via context=edit
    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            "https://wp-media.example/wp-json/wp/v2/media/555",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 555,
                    "source_url": "https://wp-media.example/wp-content/uploads/recovered.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        # Note: resolve_mapping uses get_wp_media_service() default adapter_factory unless
        # httpx is mocked globally; respx intercepts httpx.AsyncClient globally, but SSRF DNS
        # lookup runs unless mocked. Let's patch socket.getaddrinfo or use a public IP mock.
        import socket

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                socket,
                "getaddrinfo",
                lambda host, port, *a, **kw: [
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))
                ],
            )
            resolve_resp = await api_client.post(
                f"/api/v1/wordpress/media-mappings/{mapping_id}/resolve",
                headers=headers,
                json={"action": "attach_existing", "wp_media_id": "555", "note": "Verified in WP"},
            )
    assert resolve_resp.status_code == 200
    assert resolve_resp.json()["sync_status"] == "synced"
    assert resolve_resp.json()["wp_media_id"] == "555"

    job_after = await api_client.get(f"/api/v1/wordpress/media-jobs/{job_id}", headers=headers)
    assert job_after.json()["status"] == "completed"


@pytest.mark.asyncio
async def test_preflight_and_draft_worker_block_unsynced_media_and_resolve_synced(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    tenant_id = f"t_pf_{uuid.uuid4().hex[:8]}"
    seeded = await _seed_media_site_and_asset(db_session, tenant_id=tenant_id)
    uid = uuid.uuid4().hex[:8]

    project = ContentProject(
        id=f"prj_{uid}",
        tenant_id=tenant_id,
        site_id=seeded["site_id"],
        title="Media Preflight Project",
        language="fa",
        status="approved",
    )
    db_session.add(project)
    await db_session.flush()
    brief = ContentBrief(
        id=f"brf_{uid}",
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=seeded["site_id"],
        version=1,
        status="approved",
        eligible_for_production=True,
        brief_json={},
        cost_basis="unknown",
    )
    db_session.add(brief)
    await db_session.flush()

    article = Article(
        id=f"art_{uid}",
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=seeded["site_id"],
        brief_id=brief.id,
        version=1,
        status="approved",
        ready_for_handoff=True,
        title="مقاله با تصویر داخلی",
        slug="article-internal-media",
        language="fa",
        blocks_json=[
            {"type": "core/paragraph", "content": "پاراگراف اول"},
            {"type": "core/image", "media_asset_id": seeded["asset_id"], "alt": "", "caption": ""},
        ],
        serialized_html="<p>پاراگراف اول</p>",
        word_count=2,
    )
    db_session.add(article)
    await db_session.flush()

    seo = ArticleSeoEnrichment(
        id=f"seo_{uid}",
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=seeded["site_id"],
        article_id=article.id,
        version=1,
        status="approved",
        ready_for_handoff=True,
        validation_passed=True,
        seo_title="عنوان سئو",
        meta_description="توضیحات متای سئو",
        focus_keyword="تست رسانه",
        slug="article-internal-media",
        internal_links_json=[],
        external_links_json=[],
    )
    db_session.add(seo)
    await db_session.flush()
    project.approved_article_id = article.id
    project.approved_seo_enrichment_id = seo.id
    await db_session.commit()

    headers = {"X-Tenant-Id": tenant_id, "X-Dev-User": "editor@test.local"}

    # 1. Preflight blocks when media_asset_id is not synced to target WordPress site
    pf_resp = await api_client.post(
        f"/api/v1/projects/{project.id}/wordpress/preflight", headers=headers
    )
    assert pf_resp.status_code == 200
    pf_data = pf_resp.json()
    assert pf_data["ok"] is False
    assert any(e["code"] == "media_not_synced_to_wordpress" for e in pf_data["blocking_errors"])

    # 2. Mark mapping as synced and re-run preflight
    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        await WordPressMediaRepository().upsert_mapping(
            tdb,
            tenant_id=tenant_id,
            site_id=seeded["site_id"],
            media_asset_id=seeded["asset_id"],
            sha256_uploaded=seeded["sha256"],
            sync_status="synced",
            wp_media_id="654",
            wp_source_url="https://wp-media.example/wp-content/uploads/synced.webp",
            wp_mime_type="image/webp",
            last_synced_at=datetime.now(UTC),
        )
        await tdb.commit()

    pf_ok = await api_client.post(
        f"/api/v1/projects/{project.id}/wordpress/preflight", headers=headers
    )
    assert pf_ok.status_code == 200
    assert pf_ok.json()["ok"] is True
    preview = pf_ok.json()["serialized_html_preview"]
    assert 'class="wp-image-654"' in preview
    assert "https://wp-media.example/wp-content/uploads/synced.webp" in preview
    assert "متن جایگزین فارسی" in preview

    # 3. Draft worker also fails closed if mapping becomes unsynced before worker runs
    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        mapping = await WordPressMediaRepository().get_mapping_by_asset(
            tdb,
            tenant_id=tenant_id,
            site_id=seeded["site_id"],
            media_asset_id=seeded["asset_id"],
        )
        assert mapping is not None
        mapping.sync_status = "requires_attention"
        draft_job = WordPressSyncJob(
            id=f"wpj_{uid}",
            tenant_id=tenant_id,
            site_id=seeded["site_id"],
            project_id=project.id,
            article_id=article.id,
            article_version=1,
            seo_enrichment_id=seo.id,
            seo_version=1,
            idempotency_key=f"idem_{uid}",
            job_type="create_draft",
            requested_status="draft",
            status="queued",
        )
        tdb.add(draft_job)
        await tdb.flush()
        tdb.add(
            WordPressSyncDispatch(
                job_id=draft_job.id,
                tenant_id=tenant_id,
                status="queued",
                available_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
        await tdb.commit()

    draft_worker = WordPressSyncWorker(session_factory=session_factory, wakeup_bus=_NoopWakeupBus())
    assert await draft_worker.process_job(tenant_id=tenant_id, job_id=f"wpj_{uid}") is True
    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        finished_job = (
            await tdb.execute(select(WordPressSyncJob).where(WordPressSyncJob.id == f"wpj_{uid}"))
        ).scalar_one()
        assert finished_job.status == "preflight_failed"
        assert finished_job.error_code == "wp_media_requires_attention"


@pytest.mark.asyncio
async def test_wp_media_cross_asset_dedup_passes_preflight_for_both_assets(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    tenant_id = f"t_dedup_pf_{uuid.uuid4().hex[:8]}"
    shared_bytes = b"shared-webp-bytes-across-assets"
    seeded = await _seed_media_site_and_asset(
        db_session, tenant_id=tenant_id, raw_bytes=shared_bytes
    )
    uid2 = uuid.uuid4().hex[:8]
    asset_b_id = f"med_{uid2}"
    web_key_b = f"tenants/{tenant_id}/assets/{asset_b_id}/web.webp"
    db_session.add(
        MediaAsset(
            id=asset_b_id,
            tenant_id=tenant_id,
            site_id=seeded["site_id"],
            sha256_original=hashlib.sha256(b"orig-b-different").hexdigest(),
            original_filename="b.png",
            mime_type="image/png",
            byte_size=50,
            derived_byte_size=len(shared_bytes),
            width=800,
            height=600,
            storage_bucket=seeded["bucket"],
            original_object_key=f"tenants/{tenant_id}/assets/{asset_b_id}/original.png",
            variants_json={
                "web": {"key": web_key_b, "bytes": len(shared_bytes), "mime_type": "image/webp"}
            },
            alt_text="تصویر دوم",
            status="ready",
        )
    )

    project = ContentProject(
        id=f"prj_{uid2}",
        tenant_id=tenant_id,
        site_id=seeded["site_id"],
        title="Cross-Asset Dedup Preflight",
        language="fa",
        status="approved",
    )
    db_session.add(project)
    await db_session.flush()
    brief = ContentBrief(
        id=f"brf_{uid2}",
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=seeded["site_id"],
        version=1,
        status="approved",
        eligible_for_production=True,
        brief_json={},
        cost_basis="unknown",
    )
    db_session.add(brief)
    await db_session.flush()
    article = Article(
        id=f"art_{uid2}",
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=seeded["site_id"],
        brief_id=brief.id,
        version=1,
        status="approved",
        ready_for_handoff=True,
        title="مقاله با دو تصویر همسان",
        slug="two-identical-images",
        language="fa",
        blocks_json=[
            {"type": "core/image", "media_asset_id": seeded["asset_id"], "alt": "", "caption": ""},
            {"type": "core/image", "media_asset_id": asset_b_id, "alt": "", "caption": ""},
        ],
        serialized_html="<p>init</p>",
        word_count=2,
    )
    db_session.add(article)
    await db_session.flush()
    seo = ArticleSeoEnrichment(
        id=f"seo_{uid2}",
        tenant_id=tenant_id,
        project_id=project.id,
        site_id=seeded["site_id"],
        article_id=article.id,
        version=1,
        status="approved",
        ready_for_handoff=True,
        validation_passed=True,
        seo_title="عنوان",
        meta_description="توضیح",
        focus_keyword="کلیدواژه",
        slug="two-identical-images",
        internal_links_json=[],
        external_links_json=[],
    )
    db_session.add(seo)
    await db_session.flush()
    project.approved_article_id = article.id
    project.approved_seo_enrichment_id = seo.id
    await db_session.commit()

    storage = _InMemoryStorage(
        {
            (seeded["bucket"], seeded["web_key"]): shared_bytes,
            (seeded["bucket"], web_key_b): shared_bytes,
        }
    )
    headers = {"X-Tenant-Id": tenant_id, "X-Dev-User": "editor@test.local"}
    await api_client.post(
        f"/api/v1/sites/{seeded['site_id']}/media/{seeded['asset_id']}/wordpress-upload",
        headers=headers,
    )
    await api_client.post(
        f"/api/v1/sites/{seeded['site_id']}/media/{asset_b_id}/wordpress-upload",
        headers=headers,
    )

    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    with respx.mock(assert_all_called=True) as mock:
        post_route = mock.post("https://wp-media.example/wp-json/wp/v2/media").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 888,
                    "source_url": "https://wp-media.example/wp-content/uploads/shared.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        mock.get(
            "https://wp-media.example/wp-json/wp/v2/media/888",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 888,
                    "source_url": "https://wp-media.example/wp-content/uploads/shared.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        worker = WordPressMediaSyncWorker(
            storage=storage,
            session_factory=session_factory,
            wakeup_bus=_NoopWakeupBus(),
            adapter_factory=lambda **kw: WordPressMediaAdapter(**kw),
        )
        assert await worker.poll_once() == 2
        assert post_route.call_count == 1

    pf_resp = await api_client.post(
        f"/api/v1/projects/{project.id}/wordpress/preflight", headers=headers
    )
    assert pf_resp.status_code == 200
    pf_data = pf_resp.json()
    assert pf_data["ok"] is True
    assert pf_data["blocking_errors"] == []
    assert pf_data["serialized_html_preview"].count('class="wp-image-888"') == 2


@pytest.mark.asyncio
async def test_wp_media_concurrent_jobs_and_cross_tenant_site_isolation(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    tenant_a = f"t_conc_a_{uuid.uuid4().hex[:8]}"
    tenant_b = f"t_conc_b_{uuid.uuid4().hex[:8]}"
    shared_bytes = b"concurrent-identical-webp-bytes"

    seeded_a = await _seed_media_site_and_asset(
        db_session, tenant_id=tenant_a, raw_bytes=shared_bytes
    )
    seeded_b = await _seed_media_site_and_asset(
        db_session,
        tenant_id=tenant_b,
        base_url="https://wp-b.example",
        raw_bytes=shared_bytes,
    )
    # Add second asset in tenant_a for same site, and second site in tenant_a
    uid = uuid.uuid4().hex[:8]
    asset_a2_id = f"med_{uid}a2"
    web_key_a2 = f"tenants/{tenant_a}/assets/{asset_a2_id}/web.webp"
    db_session.add(
        MediaAsset(
            id=asset_a2_id,
            tenant_id=tenant_a,
            site_id=seeded_a["site_id"],
            sha256_original=hashlib.sha256(b"orig-a2").hexdigest(),
            original_filename="a2.jpg",
            mime_type="image/jpeg",
            byte_size=40,
            derived_byte_size=len(shared_bytes),
            width=800,
            height=600,
            storage_bucket=seeded_a["bucket"],
            original_object_key=f"tenants/{tenant_a}/assets/{asset_a2_id}/original.jpg",
            variants_json={
                "web": {"key": web_key_a2, "bytes": len(shared_bytes), "mime_type": "image/webp"}
            },
            status="ready",
        )
    )
    site_a2_id = f"site_{uid}a2"
    db_session.add(
        Site(
            id=site_a2_id,
            tenant_id=tenant_a,
            name="Second Site",
            domain="wp-a2.example",
            base_url="https://wp-a2.example",
            language="fa",
        )
    )
    await db_session.flush()
    db_session.add(
        SiteIntegration(
            id=f"int_{uid}a2",
            tenant_id=tenant_a,
            site_id=site_a2_id,
            provider="wordpress",
            status="connected",
            config_json={"base_url": "https://wp-a2.example", "username": "bot"},
            encrypted_credentials="",
        )
    )
    db_session.add(
        WordPressSiteCapability(
            id=f"wpc_{uid}a2",
            tenant_id=tenant_a,
            site_id=site_a2_id,
            wp_version="6.7",
            rest_api_available=True,
            gutenberg_supported=True,
            media_upload_supported=True,
        )
    )
    await db_session.commit()

    storage = _InMemoryStorage(
        {
            (seeded_a["bucket"], seeded_a["web_key"]): shared_bytes,
            (seeded_a["bucket"], web_key_a2): shared_bytes,
            (seeded_b["bucket"], seeded_b["web_key"]): shared_bytes,
        }
    )
    headers_a = {"X-Tenant-Id": tenant_a, "X-Dev-User": "editor@test.local"}
    headers_b = {"X-Tenant-Id": tenant_b, "X-Dev-User": "editor@test.local"}

    r1 = await api_client.post(
        f"/api/v1/sites/{seeded_a['site_id']}/media/{seeded_a['asset_id']}/wordpress-upload",
        headers=headers_a,
    )
    r2 = await api_client.post(
        f"/api/v1/sites/{seeded_a['site_id']}/media/{asset_a2_id}/wordpress-upload",
        headers=headers_a,
    )
    job1_id = r1.json()["id"]
    job2_id = r2.json()["id"]

    # Simulate concurrent execution: pause job1 mid-upload while job2 runs.
    entered_upload = asyncio.Event()
    release_upload = asyncio.Event()
    post_count = 0

    class _PausingAdapter(WordPressMediaAdapter):
        async def upload_media(self, **kwargs):
            nonlocal post_count
            post_count += 1
            entered_upload.set()
            await release_upload.wait()
            return await super().upload_media(**kwargs)

    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("https://wp-media.example/wp-json/wp/v2/media").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 910,
                    "source_url": "https://wp-media.example/wp-content/uploads/conc.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        mock.get(
            "https://wp-media.example/wp-json/wp/v2/media/910",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 910,
                    "source_url": "https://wp-media.example/wp-content/uploads/conc.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        worker1 = WordPressMediaSyncWorker(
            storage=storage,
            session_factory=session_factory,
            worker_id="w1",
            wakeup_bus=_NoopWakeupBus(),
            adapter_factory=lambda **kw: _PausingAdapter(**kw),
        )
        worker2 = WordPressMediaSyncWorker(
            storage=storage,
            session_factory=session_factory,
            worker_id="w2",
            wakeup_bus=_NoopWakeupBus(),
            adapter_factory=lambda **kw: WordPressMediaAdapter(**kw),
        )

        task1 = asyncio.create_task(worker1.process_job(tenant_id=tenant_a, job_id=job1_id))
        await entered_upload.wait()

        # While job1 is in-flight, job2 sees `in_flight` and re-queues without calling WordPress.
        assert await worker2.process_job(tenant_id=tenant_a, job_id=job2_id) is True
        assert post_count == 1

        release_upload.set()
        assert await task1 is True

        # Advance job2's retry time so worker2 completes via canonical object dedup.
        async with open_tenant_session(tenant_a, session_factory=session_factory) as tdb:
            j2 = await WordPressMediaRepository().get_job(tdb, tenant_id=tenant_a, job_id=job2_id)
            j2.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
            await tdb.commit()

        assert await worker2.process_job(tenant_id=tenant_a, job_id=job2_id) is True
        assert post_count == 1

    # Cross-site (same tenant, different site) and cross-tenant (tenant_b) MUST NOT deduplicate.
    r_site2 = await api_client.post(
        f"/api/v1/sites/{site_a2_id}/media/{seeded_a['asset_id']}/wordpress-upload",
        headers=headers_a,
    )
    r_tb = await api_client.post(
        f"/api/v1/sites/{seeded_b['site_id']}/media/{seeded_b['asset_id']}/wordpress-upload",
        headers=headers_b,
    )
    with respx.mock(assert_all_called=True) as mock_iso:
        mock_iso.post("https://wp-a2.example/wp-json/wp/v2/media").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 920,
                    "source_url": "https://wp-a2.example/wp-content/uploads/a2.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        mock_iso.get(
            "https://wp-a2.example/wp-json/wp/v2/media/920",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 920,
                    "source_url": "https://wp-a2.example/wp-content/uploads/a2.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        mock_iso.post("https://wp-b.example/wp-json/wp/v2/media").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 930,
                    "source_url": "https://wp-b.example/wp-content/uploads/b.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        mock_iso.get(
            "https://wp-b.example/wp-json/wp/v2/media/930",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 930,
                    "source_url": "https://wp-b.example/wp-content/uploads/b.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        plain_worker = WordPressMediaSyncWorker(
            storage=storage,
            session_factory=session_factory,
            wakeup_bus=_NoopWakeupBus(),
            adapter_factory=lambda **kw: WordPressMediaAdapter(**kw),
        )
        assert (
            await plain_worker.process_job(tenant_id=tenant_a, job_id=r_site2.json()["id"]) is True
        )
        assert await plain_worker.process_job(tenant_id=tenant_b, job_id=r_tb.json()["id"]) is True

    async with open_tenant_session(tenant_a, session_factory=session_factory) as tdb:
        objs_a = (
            (
                await tdb.execute(
                    select(WordPressMediaObject).where(WordPressMediaObject.tenant_id == tenant_a)
                )
            )
            .scalars()
            .all()
        )
        assert len(objs_a) == 2
        maps_a = (
            (
                await tdb.execute(
                    select(WordPressMediaMapping).where(WordPressMediaMapping.tenant_id == tenant_a)
                )
            )
            .scalars()
            .all()
        )
        assert len(maps_a) == 3


@pytest.mark.asyncio
async def test_wp_media_lease_expiry_reclaim_fences_stale_attempt_and_blocks_duplicate_post(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    tenant_id = f"t_reclaim_{uuid.uuid4().hex[:8]}"
    raw_bytes = b"lease-reclaim-fencing-webp-bytes"
    seeded = await _seed_media_site_and_asset(db_session, tenant_id=tenant_id, raw_bytes=raw_bytes)
    await db_session.commit()

    storage = _InMemoryStorage({(seeded["bucket"], seeded["web_key"]): raw_bytes})
    headers = {"X-Tenant-Id": tenant_id, "X-Dev-User": "editor@test.local"}
    resp = await api_client.post(
        f"/api/v1/sites/{seeded['site_id']}/media/{seeded['asset_id']}/wordpress-upload",
        headers=headers,
    )
    assert resp.status_code == 202
    job_id = resp.json()["id"]

    entered_upload = asyncio.Event()
    release_upload = asyncio.Event()
    post_count = 0

    class _SlowAdapter(WordPressMediaAdapter):
        async def upload_media(self, **kwargs):
            nonlocal post_count
            post_count += 1
            entered_upload.set()
            await release_upload.wait()
            return await super().upload_media(**kwargs)

    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("https://wp-media.example/wp-json/wp/v2/media").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 940,
                    "source_url": "https://wp-media.example/wp-content/uploads/slow.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        mock.get(
            "https://wp-media.example/wp-json/wp/v2/media/940",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 940,
                    "source_url": "https://wp-media.example/wp-content/uploads/slow.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        worker1 = WordPressMediaSyncWorker(
            storage=storage,
            session_factory=session_factory,
            worker_id="stale-worker-1",
            wakeup_bus=_NoopWakeupBus(),
            adapter_factory=lambda **kw: _SlowAdapter(**kw),
        )
        worker2 = WordPressMediaSyncWorker(
            storage=storage,
            session_factory=session_factory,
            worker_id="reclaim-worker-2",
            wakeup_bus=_NoopWakeupBus(),
            adapter_factory=lambda **kw: WordPressMediaAdapter(**kw),
        )

        t1 = asyncio.create_task(worker1.process_job(tenant_id=tenant_id, job_id=job_id))
        await entered_upload.wait()

        # Simulate lease expiry on both job and dispatch while worker1 is still in HTTP I/O.
        expired_at = datetime.now(UTC) - timedelta(seconds=10)
        async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
            job = await WordPressMediaRepository().get_job(tdb, tenant_id=tenant_id, job_id=job_id)
            job.lease_expires_at = expired_at
            disp = (
                await tdb.execute(
                    select(WordPressMediaSyncDispatch).where(
                        WordPressMediaSyncDispatch.job_id == job_id
                    )
                )
            ).scalar_one()
            disp.lease_expires_at = expired_at
            await tdb.commit()

        # Worker2 reclaims the expired job (fencing_token=2) and MUST fail closed into
        # requires_attention without issuing a duplicate POST /wp/v2/media.
        assert await worker2.reclaim_expired_leases() == 1
        assert post_count == 1

        # Stale worker1 finishes HTTP and tries to commit with fencing_token=1 -> rejected.
        release_upload.set()
        assert await t1 is False
        assert post_count == 1

    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        final_job = (
            await tdb.execute(
                select(WordPressMediaSyncJob).where(WordPressMediaSyncJob.id == job_id)
            )
        ).scalar_one()
        assert final_job.status == "requires_attention"
        assert int(final_job.fencing_token) == 2

        final_obj = (
            await tdb.execute(
                select(WordPressMediaObject).where(WordPressMediaObject.tenant_id == tenant_id)
            )
        ).scalar_one()
        assert final_obj.sync_status == "requires_attention"
        assert final_obj.wp_media_id is None
        assert final_obj.claiming_job_id is None
        assert final_obj.claiming_fencing_token is None

        final_map = (
            await tdb.execute(
                select(WordPressMediaMapping).where(WordPressMediaMapping.tenant_id == tenant_id)
            )
        ).scalar_one()
        assert final_map.sync_status == "requires_attention"
        assert final_map.wp_media_id is None


@pytest.mark.asyncio
async def test_wp_media_object_fk_prevents_direct_delete_and_allows_site_cascade(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    tenant_id = f"t_fk_{uuid.uuid4().hex[:8]}"
    seeded = await _seed_media_site_and_asset(db_session, tenant_id=tenant_id)
    await db_session.commit()

    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        repo = WordPressMediaRepository()
        obj, state = await repo.acquire_or_get_media_object(
            tdb,
            tenant_id=tenant_id,
            site_id=seeded["site_id"],
            sha256_uploaded=seeded["sha256"],
            job_id="wmj_fk_test",
            fencing_token=1,
        )
        assert state == "claimed"
        await repo.finalize_media_object(
            tdb,
            tenant_id=tenant_id,
            object_id=obj.id,
            sync_status="synced",
            wp_media_id="701",
            wp_source_url="https://wp-media.example/wp-content/uploads/fk.webp",
            wp_mime_type="image/webp",
            last_synced_at=datetime.now(UTC),
            expected_job_id="wmj_fk_test",
            expected_fencing_token=1,
        )
        await repo.upsert_mapping(
            tdb,
            tenant_id=tenant_id,
            site_id=seeded["site_id"],
            media_asset_id=seeded["asset_id"],
            wp_media_object_id=obj.id,
            sha256_uploaded=seeded["sha256"],
            sync_status="synced",
            wp_media_id="701",
            wp_source_url="https://wp-media.example/wp-content/uploads/fk.webp",
        )
        await tdb.commit()

    # Direct delete of referenced canonical object MUST be blocked by the composite FK.
    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        with pytest.raises(IntegrityError):
            await tdb.execute(
                delete(WordPressMediaObject).where(WordPressMediaObject.tenant_id == tenant_id)
            )
            await tdb.flush()
        await tdb.rollback()

    # Deleting the parent Site cascades cleanly across both tables.
    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        await tdb.execute(delete(Site).where(Site.id == seeded["site_id"]))
        await tdb.commit()

    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        objs = (
            (
                await tdb.execute(
                    select(WordPressMediaObject).where(WordPressMediaObject.tenant_id == tenant_id)
                )
            )
            .scalars()
            .all()
        )
        maps = (
            (
                await tdb.execute(
                    select(WordPressMediaMapping).where(
                        WordPressMediaMapping.tenant_id == tenant_id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert objs == []
        assert maps == []


@pytest.mark.asyncio
async def test_wp_media_stale_attempt_pauses_before_acquire_cannot_overwrite_newer_owner(
    api_client: AsyncClient,
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    tenant_id = f"t_r1a_{uuid.uuid4().hex[:8]}"
    raw_bytes = b"r1a-stale-before-acquire-bytes"
    seeded = await _seed_media_site_and_asset(db_session, tenant_id=tenant_id, raw_bytes=raw_bytes)
    await db_session.commit()

    entered_w1_minio = asyncio.Event()
    release_w1_minio = asyncio.Event()

    class _PauseFirstReadStorage(_InMemoryStorage):
        def __init__(self, objects: dict[tuple[str, str], bytes]) -> None:
            super().__init__(objects)
            self.calls = 0

        async def get_bytes(self, *, bucket: str, object_key: str) -> bytes:
            self.calls += 1
            if self.calls == 1:
                entered_w1_minio.set()
                await release_w1_minio.wait()
            return await super().get_bytes(bucket=bucket, object_key=object_key)

    storage = _PauseFirstReadStorage({(seeded["bucket"], seeded["web_key"]): raw_bytes})
    headers = {"X-Tenant-Id": tenant_id, "X-Dev-User": "editor@test.local"}
    resp = await api_client.post(
        f"/api/v1/sites/{seeded['site_id']}/media/{seeded['asset_id']}/wordpress-upload",
        headers=headers,
    )
    assert resp.status_code == 202
    job_id = resp.json()["id"]

    entered_w2_upload = asyncio.Event()
    release_w2_upload = asyncio.Event()
    post_count = 0

    class _PauseW2Adapter(WordPressMediaAdapter):
        async def upload_media(self, **kwargs):
            nonlocal post_count
            post_count += 1
            entered_w2_upload.set()
            await release_w2_upload.wait()
            return await super().upload_media(**kwargs)

    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("https://wp-media.example/wp-json/wp/v2/media").mock(
            return_value=httpx.Response(
                201,
                json={
                    "id": 950,
                    "source_url": "https://wp-media.example/wp-content/uploads/r1a.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        mock.get(
            "https://wp-media.example/wp-json/wp/v2/media/950",
            params={"context": "edit"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 950,
                    "source_url": "https://wp-media.example/wp-content/uploads/r1a.webp",
                    "mime_type": "image/webp",
                    "media_type": "image",
                },
            )
        )
        worker1 = WordPressMediaSyncWorker(
            storage=storage,
            session_factory=session_factory,
            worker_id="stale-w1",
            wakeup_bus=_NoopWakeupBus(),
            adapter_factory=lambda **kw: _PauseW2Adapter(**kw),
        )
        worker2 = WordPressMediaSyncWorker(
            storage=storage,
            session_factory=session_factory,
            worker_id="newer-w2",
            wakeup_bus=_NoopWakeupBus(),
            adapter_factory=lambda **kw: _PauseW2Adapter(**kw),
        )

        # 1. Worker1 claims job (token=1) and pauses before acquire_or_get_media_object.
        t1 = asyncio.create_task(worker1.process_job(tenant_id=tenant_id, job_id=job_id))
        await entered_w1_minio.wait()

        # 2. Lease expires.
        expired_at = datetime.now(UTC) - timedelta(seconds=10)
        async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
            job = await WordPressMediaRepository().get_job(tdb, tenant_id=tenant_id, job_id=job_id)
            job.lease_expires_at = expired_at
            disp = (
                await tdb.execute(
                    select(WordPressMediaSyncDispatch).where(
                        WordPressMediaSyncDispatch.job_id == job_id
                    )
                )
            ).scalar_one()
            disp.lease_expires_at = expired_at
            await tdb.commit()

        # 3. Worker2 reclaims job (token=2), claims canonical object, and pauses in HTTP POST.
        t2 = asyncio.create_task(worker2.process_job(tenant_id=tenant_id, job_id=job_id))
        await entered_w2_upload.wait()

        # 4. Worker1 resumes with token=1: must see `stale`, return False, and NOT POST.
        release_w1_minio.set()
        assert await t1 is False
        assert post_count == 1

        async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
            mid_obj = (
                await tdb.execute(
                    select(WordPressMediaObject).where(WordPressMediaObject.tenant_id == tenant_id)
                )
            ).scalar_one()
            assert mid_obj.sync_status == "uploading"
            assert mid_obj.claiming_job_id == job_id
            assert int(mid_obj.claiming_fencing_token or 0) == 2

        # 5. Worker2 finishes cleanly.
        release_w2_upload.set()
        assert await t2 is True
        assert post_count == 1

    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        done_job = await WordPressMediaRepository().get_job(tdb, tenant_id=tenant_id, job_id=job_id)
        assert done_job.status == "completed"
        assert done_job.wp_media_id == "950"


@pytest.mark.asyncio
async def test_wp_media_atomic_finalize_media_object_rejects_stale_fencing_token(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    tenant_id = f"t_r1b_{uuid.uuid4().hex[:8]}"
    seeded = await _seed_media_site_and_asset(db_session, tenant_id=tenant_id)
    await db_session.commit()

    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        repo = WordPressMediaRepository()
        obj, state = await repo.acquire_or_get_media_object(
            tdb,
            tenant_id=tenant_id,
            site_id=seeded["site_id"],
            sha256_uploaded=seeded["sha256"],
            job_id="wmj_r1b",
            fencing_token=2,
        )
        assert state == "claimed"
        assert int(obj.claiming_fencing_token or 0) == 2
        await tdb.commit()

    # Stale attempt (token=1) must update 0 rows via atomic UPDATE ... RETURNING.
    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        stale_res = await WordPressMediaRepository().finalize_media_object(
            tdb,
            tenant_id=tenant_id,
            object_id=obj.id,
            sync_status="synced",
            wp_media_id="999",
            wp_source_url="https://wp-media.example/wp-content/uploads/stale.webp",
            expected_job_id="wmj_r1b",
            expected_fencing_token=1,
        )
        assert stale_res is None
        await tdb.commit()

    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        current = (
            await tdb.execute(select(WordPressMediaObject).where(WordPressMediaObject.id == obj.id))
        ).scalar_one()
        assert current.sync_status == "uploading"
        assert current.wp_media_id is None
        assert int(current.claiming_fencing_token or 0) == 2

    # Valid owner (token=2) succeeds atomically.
    async with open_tenant_session(tenant_id, session_factory=session_factory) as tdb:
        ok_res = await WordPressMediaRepository().finalize_media_object(
            tdb,
            tenant_id=tenant_id,
            object_id=obj.id,
            sync_status="synced",
            wp_media_id="955",
            wp_source_url="https://wp-media.example/wp-content/uploads/valid.webp",
            wp_mime_type="image/webp",
            last_synced_at=datetime.now(UTC),
            expected_job_id="wmj_r1b",
            expected_fencing_token=2,
        )
        assert ok_res is not None
        assert ok_res.sync_status == "synced"
        assert ok_res.wp_media_id == "955"
        assert ok_res.claiming_job_id is None
        assert ok_res.claiming_fencing_token is None
        await tdb.commit()
