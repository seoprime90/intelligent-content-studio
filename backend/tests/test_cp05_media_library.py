"""CP05-PR1 tests: MinIO storage, image validation/EXIF stripping, RLS, quotas, and Media API."""

from __future__ import annotations

import asyncio
import io
import os
import socket
import uuid

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import Header
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from icpe.api.deps import get_object_storage
from icpe.config import Settings
from icpe.db.media_models import (
    MediaAsset,
    MediaAssetUsage,
    MediaAuditEvent,
    MediaProcessingJob,
)
from icpe.db.models import (
    Article,
    ContentBrief,
    ContentProject,
    Site,
    Tenant,
)
from icpe.db.session import open_tenant_session
from icpe.integrations.object_storage import (
    InMemoryObjectStorage,
    MinioObjectStorage,
    ObjectStorageError,
    build_asset_object_key,
    validate_tenant_object_key,
)
from icpe.repositories.media import MediaRepository
from icpe.security.auth import (
    TenantContext,
    get_authoritative_tenant_context,
    get_tenant_context,
)
from icpe.services.image_processing import (
    ImageValidationError,
    process_image_sync,
    validate_image_bytes,
)
from icpe.services.media_service import MediaProcessingWorker


def _make_png_bytes(
    width: int = 32, height: int = 24, color: tuple[int, int, int] = (12, 90, 200)
) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_jpeg_with_gps_exif() -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (600, 300), (200, 40, 40))
    exif = Image.Exif()
    exif[274] = 6  # Orientation: Rotate 90 CW
    exif[34853] = {1: "N", 2: (35.0, 41.0, 0.0)}  # GPSInfo tag
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


def _tcp_reachable(endpoint: str) -> bool:
    host, _, port_str = endpoint.partition(":")
    port = int(port_str or "9000")
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def test_storage_key_isolation_and_presigned_ttl_bounds() -> None:
    key = build_asset_object_key(tenant_id="ten-1", asset_id="med_1", filename="original.png")
    assert key == "tenants/ten-1/assets/med_1/original.png"
    assert validate_tenant_object_key(key, tenant_id="ten-1") == key

    with pytest.raises(ObjectStorageError):
        validate_tenant_object_key(key, tenant_id="ten-2")
    with pytest.raises(ObjectStorageError):
        validate_tenant_object_key("tenants/ten-1/assets/../secret.png")
    with pytest.raises(ObjectStorageError):
        validate_tenant_object_key("public/file.png")


@pytest.mark.asyncio
async def test_in_memory_storage_presign_ttl_enforced() -> None:
    store = InMemoryObjectStorage()
    key = build_asset_object_key(tenant_id="t1", asset_id="med_1", filename="web.webp")
    await store.put_bytes(
        bucket="icpe-media", object_key=key, data=b"webp", content_type="image/webp"
    )
    url = await store.presign_get(bucket="icpe-media", object_key=key, ttl_seconds=300)
    assert "X-Amz-Expires=300" in url

    with pytest.raises(ObjectStorageError):
        await store.presign_get(bucket="icpe-media", object_key=key, ttl_seconds=301)
    with pytest.raises(ObjectStorageError):
        await store.presign_get(bucket="icpe-media", object_key=key, ttl_seconds=0)


def test_image_validation_magic_bytes_limits_and_exif_stripping() -> None:
    # Reject SVG and GIF even if disguised
    with pytest.raises(ImageValidationError) as svg_exc:
        validate_image_bytes(
            b"<svg><script>alert(1)</script></svg>",
            max_upload_bytes=10_000_000,
            max_image_pixels=25_000_000,
        )
    assert svg_exc.value.code == "unsupported_image_format"

    with pytest.raises(ImageValidationError) as gif_exc:
        validate_image_bytes(
            b"GIF89a\x01\x00\x01\x00\x80\x00\x00",
            max_upload_bytes=10_000_000,
            max_image_pixels=25_000_000,
        )
    assert gif_exc.value.code == "unsupported_image_format"

    # Reject oversized byte payload
    with pytest.raises(ImageValidationError) as size_exc:
        validate_image_bytes(
            b"\xff\xd8\xff" + b"0" * 100, max_upload_bytes=50, max_image_pixels=25_000_000
        )
    assert size_exc.value.code == "file_too_large"

    # Reject decoded pixel bomb
    png_100x100 = _make_png_bytes(100, 100)
    with pytest.raises(ImageValidationError) as px_exc:
        validate_image_bytes(png_100x100, max_upload_bytes=10_000_000, max_image_pixels=5000)
    assert px_exc.value.code in ("image_too_large", "decompression_bomb")

    # Normalize EXIF orientation (600x300 rotated 90 CW -> 300x600) and strip GPS EXIF
    raw_jpg = _make_jpeg_with_gps_exif()
    processed = process_image_sync(
        raw_jpg, max_upload_bytes=10 * 1024 * 1024, max_image_pixels=25_000_000
    )
    assert processed.mime_type == "image/jpeg"
    assert processed.width == 300
    assert processed.height == 600
    with Image.open(io.BytesIO(processed.web_bytes)) as web_img:
        assert web_img.format == "WEBP"
        assert len(web_img.getexif()) == 0
        assert "exif" not in web_img.info
    with Image.open(io.BytesIO(processed.thumb_bytes)) as thumb_img:
        assert thumb_img.format == "WEBP"
        assert max(thumb_img.size) <= 400


def test_production_minio_and_media_settings_validation() -> None:
    with pytest.raises(ValueError, match="MINIO_USE_SSL"):
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="bearer_jwt",
            minio_endpoint="minio.internal:9000",
            minio_use_ssl=False,
            minio_access_key="prod-access-key",
            minio_secret_key="prod-secret-key-long",
        )

    with pytest.raises(ValueError, match="MEDIA_PRESIGNED_URL_TTL_SECONDS"):
        Settings(_env_file=None, icpe_env="test", media_presigned_url_ttl_seconds=301)

    with pytest.raises(ValueError, match="MEDIA_MAX_UPLOAD_BYTES"):
        Settings(_env_file=None, icpe_env="test", media_max_upload_bytes=20 * 1024 * 1024)

    defaults = Settings(_env_file=None, icpe_env="test")
    assert defaults.media_tenant_quota_bytes == 1_073_741_824
    assert defaults.media_tenant_quota_count == 500

    for bad_val in (0, -1):
        with pytest.raises(ValueError, match="MEDIA_TENANT_QUOTA_BYTES"):
            Settings(_env_file=None, icpe_env="test", media_tenant_quota_bytes=bad_val)
        with pytest.raises(ValueError, match="MEDIA_TENANT_QUOTA_COUNT"):
            Settings(_env_file=None, icpe_env="test", media_tenant_quota_count=bad_val)

    with pytest.raises(ValueError):
        Settings(_env_file=None, icpe_env="test", media_tenant_quota_bytes=None)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Settings(_env_file=None, icpe_env="test", media_tenant_quota_count=None)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_real_minio_private_bucket_and_presigned_get() -> None:
    settings = Settings(_env_file=None)
    if not _tcp_reachable(settings.minio_endpoint):
        if os.environ.get("CI") == "true":
            pytest.fail(f"MinIO must be reachable in CI at {settings.minio_endpoint}")
        pytest.skip(f"Local MinIO not running at {settings.minio_endpoint}")

    storage = MinioObjectStorage(
        endpoint=settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        use_ssl=settings.minio_use_ssl,
        region=settings.minio_region,
    )
    bucket = settings.minio_bucket
    await storage.ensure_private_bucket(bucket)

    tenant_id = f"ten-minio-{uuid.uuid4().hex[:6]}"
    asset_id = f"med_{uuid.uuid4().hex[:8]}"
    key = build_asset_object_key(tenant_id=tenant_id, asset_id=asset_id, filename="original.png")
    payload = _make_png_bytes(16, 16)
    await storage.put_bytes(bucket=bucket, object_key=key, data=payload, content_type="image/png")

    try:
        # Anonymous unauthenticated GET must be denied (private bucket)
        scheme = "https" if settings.minio_use_ssl else "http"
        async with httpx.AsyncClient() as http:
            anon_resp = await http.get(f"{scheme}://{settings.minio_endpoint}/{bucket}/{key}")
            assert anon_resp.status_code in (401, 403)

            presigned = await storage.presign_get(bucket=bucket, object_key=key, ttl_seconds=60)
            signed_resp = await http.get(presigned)
            assert signed_resp.status_code == 200
            assert signed_resp.content == payload
    finally:
        await storage.delete_object(bucket=bucket, object_key=key)


@pytest.mark.asyncio
async def test_media_upload_dedup_quota_rls_usage_delete_and_worker(
    api_client: AsyncClient, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    store = InMemoryObjectStorage()
    app = api_client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_object_storage] = lambda: store

    async def _role_ctx(
        x_tenant_id: str = Header(alias="X-Tenant-Id"),
        x_dev_user: str = Header(default="actor", alias="X-Dev-User"),
        x_role: str = Header(default="editor", alias="X-Role"),
    ) -> TenantContext:
        return TenantContext(
            tenant_id=x_tenant_id, actor=x_dev_user, role=x_role, user_id=x_dev_user
        )

    app.dependency_overrides[get_tenant_context] = _role_ctx
    app.dependency_overrides[get_authoritative_tenant_context] = _role_ctx

    t1 = f"ten-media-1-{uuid.uuid4().hex[:6]}"
    t2 = f"ten-media-2-{uuid.uuid4().hex[:6]}"
    db_session.add(Tenant(id=t1, name="Media Tenant 1", status="active"))
    db_session.add(Tenant(id=t2, name="Media Tenant 2", status="active"))
    await db_session.commit()

    h_ed1 = {"X-Tenant-Id": t1, "X-Dev-User": "editor-1", "X-Role": "editor"}
    h_vw1 = {"X-Tenant-Id": t1, "X-Dev-User": "viewer-1", "X-Role": "viewer"}
    h_ed2 = {"X-Tenant-Id": t2, "X-Dev-User": "editor-2", "X-Role": "editor"}

    png_bytes = _make_png_bytes(48, 32)

    # Role enforcement: viewer cannot upload
    assert (
        await api_client.post(
            "/api/v1/media/upload",
            headers=h_vw1,
            files={"file": ("photo.png", png_bytes, "image/png")},
        )
    ).status_code == 403

    # Upload valid PNG with Persian alt_text
    up1 = await api_client.post(
        "/api/v1/media/upload",
        headers=h_ed1,
        files={"file": ("kafsh.png", png_bytes, "image/png")},
        data={
            "title": "کفش کوهنوردی",
            "alt_text": "نمای کناری کفش کوهنوردی",
            "caption": "کپشن فارسی",
        },
    )
    assert up1.status_code == 201
    asset1 = up1.json()
    assert asset1["deduplicated"] is False
    assert asset1["status"] == "processing"
    assert "X-Amz-Expires=300" in asset1["preview_url"]

    # Duplicate upload in same tenant -> returns existing canonical asset without duplicating
    up_dup = await api_client.post(
        "/api/v1/media/upload",
        headers=h_ed1,
        files={"file": ("kafsh-copy.png", png_bytes, "image/png")},
    )
    assert up_dup.status_code == 201
    assert up_dup.json()["id"] == asset1["id"]
    assert up_dup.json()["deduplicated"] is True

    # Same bytes in a DIFFERENT tenant -> allowed and completely isolated
    up2 = await api_client.post(
        "/api/v1/media/upload",
        headers=h_ed2,
        files={"file": ("kafsh.png", png_bytes, "image/png")},
    )
    assert up2.status_code == 201
    assert up2.json()["id"] != asset1["id"]
    assert up2.json()["deduplicated"] is False

    # Cross-tenant GET/PATCH/DELETE -> 404
    assert (await api_client.get(f"/api/v1/media/{asset1['id']}", headers=h_ed2)).status_code == 404
    assert (
        await api_client.patch(
            f"/api/v1/media/{asset1['id']}", headers=h_ed2, json={"alt_text": "hack"}
        )
    ).status_code == 404
    assert (
        await api_client.delete(f"/api/v1/media/{asset1['id']}", headers=h_ed2)
    ).status_code == 404

    # Run MediaProcessingWorker -> generates web.webp & thumb.webp and sets status=ready
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    worker = MediaProcessingWorker(session_factory=factory, storage=store, worker_id="w-media-1")
    assert await worker.poll_once() == 2

    fetched = (await api_client.get(f"/api/v1/media/{asset1['id']}", headers=h_ed1)).json()
    assert fetched["status"] == "ready"
    assert fetched["thumb_url"] is not None
    assert "web" in fetched["variants"]
    assert "thumb" in fetched["variants"]

    # Search & PATCH metadata
    listed = (await api_client.get("/api/v1/media?q=کوهنوردی", headers=h_ed1)).json()
    assert listed["total"] == 1
    patched = (
        await api_client.patch(
            f"/api/v1/media/{asset1['id']}",
            headers=h_ed1,
            json={"alt_text": "متن جایگزین جدید"},
        )
    ).json()
    assert patched["alt_text"] == "متن جایگزین جدید"

    # Referenced asset cannot be deleted -> 409 Conflict
    site = Site(
        id=f"site_{uuid.uuid4().hex[:6]}",
        tenant_id=t1,
        name="S1",
        domain="s1.example",
        base_url="https://s1.example",
        cms_type="wordpress",
        language="fa",
        status="active",
    )
    db_session.add(site)
    await db_session.flush()
    proj = ContentProject(
        id=f"proj_{uuid.uuid4().hex[:6]}",
        tenant_id=t1,
        site_id=site.id,
        title="P1",
        language="fa",
        status="approved",
    )
    db_session.add(proj)
    await db_session.flush()
    brief = ContentBrief(
        id=f"brf_{uuid.uuid4().hex[:6]}",
        tenant_id=t1,
        project_id=proj.id,
        site_id=site.id,
        version=1,
        status="approved",
        eligible_for_production=True,
        brief_json={},
        cost_basis="unknown",
    )
    db_session.add(brief)
    await db_session.flush()
    art = Article(
        id=f"art_{uuid.uuid4().hex[:6]}",
        tenant_id=t1,
        project_id=proj.id,
        site_id=site.id,
        brief_id=brief.id,
        version=1,
        status="approved",
        ready_for_handoff=True,
        title="A1",
        language="fa",
        blocks_json=[],
        serialized_html="<p>x</p>",
        word_count=1,
        cost_basis="unknown",
    )
    db_session.add(art)
    await db_session.flush()
    usage = MediaAssetUsage(
        id=f"mau_{uuid.uuid4().hex[:6]}",
        tenant_id=t1,
        media_asset_id=asset1["id"],
        project_id=proj.id,
        article_id=art.id,
        article_version=1,
        block_index=0,
    )
    db_session.add(usage)
    await db_session.commit()

    del_conflict = await api_client.delete(f"/api/v1/media/{asset1['id']}", headers=h_ed1)
    assert del_conflict.status_code == 409

    # Remove usage -> soft delete succeeds (204)
    await db_session.delete(usage)
    await db_session.commit()
    assert (
        await api_client.delete(f"/api/v1/media/{asset1['id']}", headers=h_ed1)
    ).status_code == 204
    assert (await api_client.get(f"/api/v1/media/{asset1['id']}", headers=h_ed1)).status_code == 404

    # Audit events recorded
    audits = (
        (
            await db_session.execute(
                select(MediaAuditEvent).where(MediaAuditEvent.media_asset_id == asset1["id"])
            )
        )
        .scalars()
        .all()
    )
    assert {a.action for a in audits} >= {"upload", "process", "metadata_update", "archive"}


@pytest.mark.asyncio
async def test_concurrent_duplicate_uploads_and_rls_composite_fk(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = MediaRepository()
    t1 = f"ten-conc-1-{uuid.uuid4().hex[:6]}"
    t2 = f"ten-conc-2-{uuid.uuid4().hex[:6]}"

    async with factory() as s:
        s.add_all(
            [Tenant(id=t1, name="C1", status="active"), Tenant(id=t2, name="C2", status="active")]
        )
        await s.commit()

    sha = "a" * 64

    async def _insert_once(idx: int) -> tuple[str, bool]:
        async with open_tenant_session(t1, session_factory=factory) as s:
            asset, created = await repo.create_asset_idempotent(
                s,
                asset_id=f"med_c_{idx}_{uuid.uuid4().hex[:4]}",
                tenant_id=t1,
                site_id=None,
                sha256_original=sha,
                original_filename="dup.png",
                mime_type="image/png",
                byte_size=128,
                width=10,
                height=10,
                storage_bucket="icpe-media",
                original_object_key=f"tenants/{t1}/assets/med_{idx}/original.png",
                title="dup",
                alt_text="",
                caption="",
                category="general",
                tags=[],
            )
            await s.commit()
            return asset.id, created

    results = await asyncio.gather(*[_insert_once(i) for i in range(4)])
    ids = {r[0] for r in results}
    created_flags = [r[1] for r in results]
    assert len(ids) == 1
    assert created_flags.count(True) == 1

    # Composite FK rejects cross-tenant processing job
    canonical_id = next(iter(ids))
    async with open_tenant_session(t2, session_factory=factory) as s:
        s.add(MediaProcessingJob(id="mpj_bad", tenant_id=t2, media_asset_id=canonical_id))
        with pytest.raises(IntegrityError):
            await s.flush()
        await s.rollback()


@pytest.mark.asyncio
async def test_alembic_0010_cycle_rls_and_grants(test_db_url: str) -> None:
    from pathlib import Path

    import psycopg

    from icpe.config import derive_sync_database_url

    backend_dir = Path(__file__).resolve().parents[1]
    mig_db = f"icpe_mig_cp05_{uuid.uuid4().hex[:8]}"
    base_sync = derive_sync_database_url(test_db_url)
    admin_sync = (
        base_sync.replace("postgresql+psycopg://", "postgresql://", 1).rsplit("/", 1)[0]
        + "/postgres"
    )
    mig_sync = base_sync.rsplit("/", 1)[0] + f"/{mig_db}"
    mig_async = test_db_url.rsplit("/", 1)[0] + f"/{mig_db}"

    with psycopg.connect(admin_sync, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{mig_db}" TEMPLATE template0')

    try:
        from icpe.config import get_settings

        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))

        def _run_mig(action: str, rev: str) -> None:
            prev_async = os.environ.get("DATABASE_URL")
            prev_sync = os.environ.get("DATABASE_URL_SYNC")
            os.environ["DATABASE_URL"] = mig_async
            os.environ["DATABASE_URL_SYNC"] = mig_sync
            get_settings.cache_clear()
            try:
                if action == "upgrade":
                    command.upgrade(cfg, rev)
                else:
                    command.downgrade(cfg, rev)
            finally:
                if prev_async is not None:
                    os.environ["DATABASE_URL"] = prev_async
                if prev_sync is not None:
                    os.environ["DATABASE_URL_SYNC"] = prev_sync
                get_settings.cache_clear()

        await asyncio.to_thread(_run_mig, "upgrade", "head")

        engine = create_async_engine(mig_async)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        """
                        DO $$
                        BEGIN
                            IF NOT EXISTS (
                                SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime'
                            ) THEN
                                CREATE ROLE icpe_app_runtime NOLOGIN NOBYPASSRLS;
                            END IF;
                            IF NOT EXISTS (
                                SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly'
                            ) THEN
                                CREATE ROLE icpe_mcp_readonly NOLOGIN NOBYPASSRLS;
                            END IF;
                        END $$;
                        """
                    )
                )
            await asyncio.to_thread(_run_mig, "downgrade", "0009_cp04_wordpress_publisher")
            await asyncio.to_thread(_run_mig, "upgrade", "head")

            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO tenants (id, name, status, created_at, updated_at) "
                        "VALUES ('ten-a', 'A', 'active', now(), now()), "
                        "('ten-b', 'B', 'active', now(), now())"
                    )
                )
                await conn.execute(
                    text(
                        "INSERT INTO media_assets (id, tenant_id, sha256_original, "
                        "original_filename, mime_type, byte_size, width, height, "
                        "storage_bucket, original_object_key, variants_json, title, alt_text, "
                        "caption, category, tags_json, status, created_at, updated_at) "
                        "VALUES ('med_a', 'ten-a', 'aaaa', 'a.png', 'image/png', 10, 1, 1, 'b', "
                        "'tenants/ten-a/assets/med_a/original.png', '{}', 'a', '', '', "
                        "'general', '[]', 'ready', now(), now())"
                    )
                )
                await conn.execute(
                    text(
                        "INSERT INTO media_audit_events (id, tenant_id, media_asset_id, actor, "
                        "action, details_json, created_at) "
                        "VALUES ('mae_a', 'ten-a', 'med_a', 'actor', 'upload', '{}', now())"
                    )
                )

            async with engine.begin() as conn:
                await conn.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                await conn.execute(
                    text("SELECT set_config('app.current_tenant_id', 'ten-b', true)")
                )
                cnt_b = (await conn.execute(text("SELECT count(*) FROM media_assets"))).scalar_one()
                assert cnt_b == 0

                await conn.execute(
                    text("SELECT set_config('app.current_tenant_id', 'ten-a', true)")
                )
                from sqlalchemy.exc import ProgrammingError

                with pytest.raises(ProgrammingError):
                    await conn.execute(
                        text("UPDATE media_audit_events SET action = 'tamper' WHERE id = 'mae_a'")
                    )

            async with engine.begin() as conn:
                await conn.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                await conn.execute(
                    text("SELECT set_config('app.current_tenant_id', 'ten-a', true)")
                )
                with pytest.raises(ProgrammingError):
                    await conn.execute(text("DELETE FROM media_audit_events WHERE id = 'mae_a'"))

            async with engine.begin() as conn:
                await conn.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                await conn.execute(
                    text("SELECT set_config('app.current_tenant_id', 'ten-b', true)")
                )
                audit_b = (
                    await conn.execute(text("SELECT count(*) FROM media_audit_events"))
                ).scalar_one()
                assert audit_b == 0

            # Audit retention: permanent asset purge must preserve media_audit_events
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM media_assets WHERE id = 'med_a'"))
                audit_row = (
                    await conn.execute(
                        text(
                            "SELECT media_asset_id, tenant_id, action "
                            "FROM media_audit_events WHERE id = 'mae_a'"
                        )
                    )
                ).one()
                assert audit_row == ("med_a", "ten-a", "upload")
        finally:
            await engine.dispose()
    finally:
        with psycopg.connect(admin_sync, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{mig_db}" WITH (FORCE)')


@pytest.mark.asyncio
async def test_tenant_quota_enforcement_blocks_excess_upload(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    from icpe.api.deps import get_media_service
    from icpe.services.media_service import MediaService

    store = InMemoryObjectStorage()
    quota_settings = Settings(
        _env_file=None,
        icpe_env="test",
        media_tenant_quota_bytes=50,
    )
    app = api_client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_media_service] = lambda: MediaService(
        storage=store, settings=quota_settings
    )

    t1 = f"ten-quota-{uuid.uuid4().hex[:6]}"
    db_session.add(Tenant(id=t1, name="Quota Tenant", status="active"))
    await db_session.commit()

    png = _make_png_bytes(32, 32)
    assert len(png) > 50
    resp = await api_client.post(
        "/api/v1/media/upload",
        headers={"X-Tenant-Id": t1, "X-Dev-User": "ed-1", "X-Role": "editor"},
        files={"file": ("big.png", png, "image/png")},
    )
    assert resp.status_code == 413


@pytest.mark.asyncio
async def test_site_deletion_sets_site_id_null_and_preserves_tenant_id(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = MediaRepository()
    t1 = f"ten-site-del-{uuid.uuid4().hex[:6]}"
    site_id = f"site_{uuid.uuid4().hex[:6]}"

    async with factory() as s:
        s.add(Tenant(id=t1, name="Site Del Tenant", status="active"))
        await s.flush()
        s.add(
            Site(
                id=site_id,
                tenant_id=t1,
                name="S-Del",
                domain="sdel.example",
                base_url="https://sdel.example",
                cms_type="wordpress",
                language="fa",
                status="active",
            )
        )
        await s.commit()

    async with open_tenant_session(t1, session_factory=factory) as s:
        asset, _ = await repo.create_asset_idempotent(
            s,
            asset_id="med_sdel",
            tenant_id=t1,
            site_id=site_id,
            sha256_original="c" * 64,
            original_filename="sdel.png",
            mime_type="image/png",
            byte_size=64,
            width=10,
            height=10,
            storage_bucket="icpe-media",
            original_object_key=f"tenants/{t1}/assets/med_sdel/original.png",
            title="sdel",
            alt_text="",
            caption="",
            category="general",
            tags=[],
        )
        await s.commit()
        asset_id = asset.id

    async with factory() as s:
        site_row = (await s.execute(select(Site).where(Site.id == site_id))).scalar_one()
        await s.delete(site_row)
        await s.commit()

    async with open_tenant_session(t1, session_factory=factory) as s:
        refreshed = (
            await s.execute(select(MediaAsset).where(MediaAsset.id == asset_id))
        ).scalar_one()
        assert refreshed.site_id is None
        assert refreshed.tenant_id == t1


@pytest.mark.asyncio
async def test_concurrent_image_processing_enforces_pixel_limits_without_global_race() -> None:
    from PIL import Image as PilImage

    from icpe.services.image_processing import MAX_GLOBAL_IMAGE_PIXELS, process_image_bounded

    sem = asyncio.Semaphore(4)
    small_png = _make_png_bytes(20, 20)
    big_png = _make_png_bytes(100, 100)  # 10,000 pixels

    async def _run_ok() -> int:
        res = await process_image_bounded(
            small_png, semaphore=sem, max_upload_bytes=1_000_000, max_image_pixels=1_000
        )
        return res.width * res.height

    async def _run_too_big() -> str:
        try:
            await process_image_bounded(
                big_png, semaphore=sem, max_upload_bytes=1_000_000, max_image_pixels=5_000
            )
            return "unexpected_ok"
        except ImageValidationError as exc:
            return exc.code

    results = await asyncio.gather(
        *([_run_ok() for _ in range(6)] + [_run_too_big() for _ in range(6)])
    )
    assert results[:6] == [400] * 6
    assert results[6:] == ["image_too_large"] * 6
    assert PilImage.MAX_IMAGE_PIXELS == MAX_GLOBAL_IMAGE_PIXELS


@pytest.mark.asyncio
async def test_minio_orphan_cleanup_on_db_failure_preserves_existing_assets(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from icpe.services.media_service import MediaService

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    store = InMemoryObjectStorage()
    t1 = f"ten-orphan-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Orphan Tenant", status="active"))
        await s.commit()

    # Seed an existing canonical asset whose MinIO object must remain untouched
    svc_ok = MediaService(storage=store)
    existing_png = _make_png_bytes(16, 16, (1, 2, 3))
    async with open_tenant_session(t1, session_factory=factory) as s:
        existing_read = await svc_ok.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="keep.png", data=existing_png
        )

    # Simulate DB failure after MinIO put_bytes succeeds on a brand-new image
    class _FailingRepo(MediaRepository):
        async def create_processing_job_with_dispatch(
            self, db: AsyncSession, **kwargs: object
        ) -> object:  # type: ignore[override]
            raise RuntimeError("simulated_db_failure")

    svc_fail = MediaService(storage=store, media_repo=_FailingRepo())
    new_png = _make_png_bytes(24, 24, (9, 8, 7))

    before_keys = set(store._objects.keys())
    with pytest.raises(RuntimeError, match="simulated_db_failure"):
        async with open_tenant_session(t1, session_factory=factory) as s:
            await svc_fail.upload_asset(
                s, tenant_id=t1, actor="ed-1", filename="orphan.png", data=new_png
            )

    # Compensating cleanup removed the orphaned object and preserved the existing canonical object
    after_keys = set(store._objects.keys())
    assert after_keys == before_keys
    assert len(after_keys) == 1
    assert existing_read.id in next(iter(after_keys))[1]


@pytest.mark.asyncio
async def test_concurrent_uploads_cannot_exceed_tenant_quota(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from fastapi import HTTPException

    from icpe.services.media_service import MediaService

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    store = InMemoryObjectStorage()
    quota_settings = Settings(_env_file=None, icpe_env="test", media_tenant_quota_count=1)
    svc = MediaService(storage=store, settings=quota_settings)

    t1 = f"ten-cquota-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Concurrent Quota", status="active"))
        await s.commit()

    async def _upload_unique(idx: int) -> int:
        png = _make_png_bytes(16 + idx, 16, (idx * 20, 10, 10))
        async with open_tenant_session(t1, session_factory=factory) as s:
            try:
                await svc.upload_asset(
                    s, tenant_id=t1, actor="ed-1", filename=f"q_{idx}.png", data=png
                )
                return 201
            except HTTPException as exc:
                return exc.status_code

    statuses = await asyncio.gather(*[_upload_unique(i) for i in range(4)])
    assert statuses.count(201) == 1
    assert statuses.count(409) == 3

    # Deduplicated repeat in t1 succeeds without consuming additional quota;
    # t2's quota is completely isolated from t1.
    dup_png = _make_png_bytes(16, 16, (0, 10, 10))
    t2 = f"ten-cquota2-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t2, name="Isolated Quota", status="active"))
        await s.commit()

    async with open_tenant_session(t1, session_factory=factory) as s:
        dup_res = await svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="dup.png", data=dup_png
        )
        assert dup_res.deduplicated is True

    async with open_tenant_session(t2, session_factory=factory) as s:
        t2_res = await svc.upload_asset(
            s, tenant_id=t2, actor="ed-2", filename="t2.png", data=_make_png_bytes(19, 16)
        )
        assert t2_res.deduplicated is False


@pytest.mark.asyncio
async def test_media_worker_retry_and_terminal_failure(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = MediaRepository()
    store = InMemoryObjectStorage()
    t1 = f"ten-retry-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="R1", status="active"))
        await s.commit()

    # Missing MinIO object triggers retryable=True -> stays queued with next_retry_at
    async with open_tenant_session(t1, session_factory=factory) as s:
        asset, _ = await repo.create_asset_idempotent(
            s,
            asset_id="med_miss",
            tenant_id=t1,
            site_id=None,
            sha256_original="b" * 64,
            original_filename="miss.png",
            mime_type="image/png",
            byte_size=10,
            width=10,
            height=10,
            storage_bucket="icpe-media",
            original_object_key=f"tenants/{t1}/assets/med_miss/original.png",
            title="miss",
            alt_text="",
            caption="",
            category="general",
            tags=[],
        )
        job = await repo.create_processing_job_with_dispatch(
            s, tenant_id=t1, media_asset_id=asset.id
        )
        await s.commit()

    worker = MediaProcessingWorker(session_factory=factory, storage=store, worker_id="w-retry")
    assert await worker.poll_once() == 1

    async with open_tenant_session(t1, session_factory=factory) as s:
        j_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == job.id))
        ).scalar_one()
        assert j_row.status == "queued"
        assert j_row.attempt_count == 1
        assert j_row.next_retry_at is not None


@pytest.mark.asyncio
async def test_derived_bytes_included_in_quota_dedup_and_soft_delete(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from fastapi import HTTPException

    from icpe.services.media_service import MediaService

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = MediaRepository()
    store = InMemoryObjectStorage()
    t1 = f"ten-dquota-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Derived Quota", status="active"))
        await s.commit()

    png1 = _make_png_bytes(48, 48, (30, 120, 200))
    png2 = _make_png_bytes(49, 49, (200, 40, 60))

    # Measure expected derived size by running with generous quota first on a probe or
    # setting quota after processing asset 1.
    generous = Settings(_env_file=None, icpe_env="test", media_tenant_quota_bytes=5_000_000)
    svc_gen = MediaService(storage=store, settings=generous)
    async with open_tenant_session(t1, session_factory=factory) as s:
        a1 = await svc_gen.upload_asset(s, tenant_id=t1, actor="ed-1", filename="a1.png", data=png1)
        job1_id = (
            await s.execute(
                select(MediaProcessingJob.id).where(MediaProcessingJob.media_asset_id == a1.id)
            )
        ).scalar_one()

    worker = MediaProcessingWorker(session_factory=factory, storage=store, settings=generous)
    assert await worker.process_job(tenant_id=t1, job_id=job1_id) is True

    async with open_tenant_session(t1, session_factory=factory) as s:
        refreshed = await repo.get_asset(s, tenant_id=t1, asset_id=a1.id)
        assert refreshed.status == "ready"
        assert refreshed.derived_byte_size > 0
        expected_derived = (
            refreshed.variants_json["web"]["bytes"] + refreshed.variants_json["thumb"]["bytes"]
        )
        assert refreshed.derived_byte_size == expected_derived
        used_bytes, used_count = await repo.get_tenant_usage_totals(s, tenant_id=t1)
        assert used_bytes == len(png1) + expected_derived
        assert used_count == 1

    # Duplicate upload does not double-count original or derived bytes
    async with open_tenant_session(t1, session_factory=factory) as s:
        dup = await svc_gen.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="a1-dup.png", data=png1
        )
        assert dup.deduplicated is True
        dup_used_bytes, dup_used_count = await repo.get_tenant_usage_totals(s, tenant_id=t1)
        assert dup_used_bytes == used_bytes
        assert dup_used_count == 1

    # Tight quota: fits original png1 + png2, but NOT png1 + derived + png2
    tight_limit = used_bytes + len(png2) - 1
    assert tight_limit >= len(png1) + len(png2)
    svc_tight = MediaService(
        storage=store,
        settings=Settings(_env_file=None, icpe_env="test", media_tenant_quota_bytes=tight_limit),
    )
    async with open_tenant_session(t1, session_factory=factory) as s:
        with pytest.raises(HTTPException) as exc_info:
            await svc_tight.upload_asset(
                s, tenant_id=t1, actor="ed-1", filename="a2.png", data=png2
            )
        assert exc_info.value.status_code == 413

    # Soft-deleting a1 frees both original and derived bytes so png2 can upload
    async with open_tenant_session(t1, session_factory=factory) as s:
        await svc_tight.delete_asset(s, tenant_id=t1, asset_id=a1.id, actor="ed-1")

    async with open_tenant_session(t1, session_factory=factory) as s:
        after_del_bytes, after_del_count = await repo.get_tenant_usage_totals(s, tenant_id=t1)
        assert after_del_bytes == 0
        assert after_del_count == 0
        a2 = await svc_tight.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="a2.png", data=png2
        )
        assert a2.deduplicated is False


@pytest.mark.asyncio
async def test_processing_job_cannot_exceed_byte_quota_and_skips_minio_writes(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from icpe.services.media_service import MediaService

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = MediaRepository()
    store = InMemoryObjectStorage()
    t1 = f"ten-pquota-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Proc Quota", status="active"))
        await s.commit()

    png = _make_png_bytes(64, 64, (15, 180, 90))
    # Quota fits the original PNG upload, but not original + web.webp + thumb.webp
    tight_settings = Settings(
        _env_file=None, icpe_env="test", media_tenant_quota_bytes=len(png) + 10
    )
    svc = MediaService(storage=store, settings=tight_settings)
    async with open_tenant_session(t1, session_factory=factory) as s:
        asset = await svc.upload_asset(s, tenant_id=t1, actor="ed-1", filename="p.png", data=png)
        job_id = (
            await s.execute(
                select(MediaProcessingJob.id).where(MediaProcessingJob.media_asset_id == asset.id)
            )
        ).scalar_one()

    keys_before = set(store._objects.keys())
    worker = MediaProcessingWorker(session_factory=factory, storage=store, settings=tight_settings)
    assert await worker.process_job(tenant_id=t1, job_id=job_id) is True

    # Derived objects were never written to MinIO
    assert set(store._objects.keys()) == keys_before

    async with open_tenant_session(t1, session_factory=factory) as s:
        a_row = await repo.get_asset(s, tenant_id=t1, asset_id=asset.id)
        assert a_row.status == "failed"
        assert a_row.error_code == "tenant_quota_exceeded"
        assert a_row.derived_byte_size == 0
        used_bytes, _ = await repo.get_tenant_usage_totals(s, tenant_id=t1)
        assert used_bytes == len(png)


@pytest.mark.asyncio
async def test_concurrent_processing_jobs_cannot_exceed_byte_quota(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from icpe.services.media_service import MediaService

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = MediaRepository()
    store = InMemoryObjectStorage()
    t1 = f"ten-cproc-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Concurrent Proc", status="active"))
        await s.commit()

    pngs = [_make_png_bytes(40 + i, 40 + i, (i * 50, 90, 140)) for i in range(3)]
    total_orig = sum(len(p) for p in pngs)
    # Allow all 3 original uploads + at most 1 asset's derived variants (approx < 600 bytes)
    quota_bytes = total_orig + 400
    settings = Settings(_env_file=None, icpe_env="test", media_tenant_quota_bytes=quota_bytes)
    svc = MediaService(storage=store, settings=settings)

    job_ids: list[str] = []
    for i, png in enumerate(pngs):
        async with open_tenant_session(t1, session_factory=factory) as s:
            asset = await svc.upload_asset(
                s, tenant_id=t1, actor="ed-1", filename=f"c_{i}.png", data=png
            )
            job = (
                await s.execute(
                    select(MediaProcessingJob).where(MediaProcessingJob.media_asset_id == asset.id)
                )
            ).scalar_one()
            job_ids.append(job.id)

    worker = MediaProcessingWorker(session_factory=factory, storage=store, settings=settings)
    await asyncio.gather(*[worker.process_job(tenant_id=t1, job_id=jid) for jid in job_ids])

    async with open_tenant_session(t1, session_factory=factory) as s:
        used_bytes, used_count = await repo.get_tenant_usage_totals(s, tenant_id=t1)
        assert used_count == 3
        assert used_bytes <= quota_bytes
        rows = (
            (await s.execute(select(MediaAsset).where(MediaAsset.tenant_id == t1))).scalars().all()
        )
        ready_count = sum(1 for r in rows if r.status == "ready")
        failed_count = sum(1 for r in rows if r.status == "failed")
        assert ready_count >= 1
        assert failed_count >= 1
        assert ready_count + failed_count == 3
        for r in rows:
            if r.status == "failed":
                assert r.derived_byte_size == 0
                assert r.error_code == "tenant_quota_exceeded"
                assert ("icpe-media", f"tenants/{t1}/assets/{r.id}/web.webp") not in store._objects
                assert (
                    "icpe-media",
                    f"tenants/{t1}/assets/{r.id}/thumb.webp",
                ) not in store._objects


@pytest.mark.asyncio
async def test_worker_storage_failure_cleanup_retry_and_stale_fencing(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from icpe.integrations.object_storage import ObjectStorageError
    from icpe.services.media_service import MediaService

    class FlakyThumbStorage(InMemoryObjectStorage):
        def __init__(self) -> None:
            super().__init__()
            self.fail_thumb_once = True

        async def put_bytes(
            self, *, bucket: str, object_key: str, data: bytes, content_type: str
        ) -> None:
            if self.fail_thumb_once and object_key.endswith("/thumb.webp"):
                self.fail_thumb_once = False
                raise ObjectStorageError("transient MinIO failure on thumb")
            await super().put_bytes(
                bucket=bucket, object_key=object_key, data=data, content_type=content_type
            )

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = MediaRepository()
    store = FlakyThumbStorage()
    t1 = f"ten-flaky-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Flaky", status="active"))
        await s.commit()

    png = _make_png_bytes(32, 32, (90, 120, 150))
    svc = MediaService(storage=store)
    async with open_tenant_session(t1, session_factory=factory) as s:
        asset = await svc.upload_asset(s, tenant_id=t1, actor="ed-1", filename="f.png", data=png)
        job_id = (
            await s.execute(
                select(MediaProcessingJob.id).where(MediaProcessingJob.media_asset_id == asset.id)
            )
        ).scalar_one()

    worker = MediaProcessingWorker(session_factory=factory, storage=store, worker_id="w-flaky")
    # Attempt 1 fails on thumb.webp -> web.webp is cleaned up, no orphans, job queued for retry
    assert await worker.process_job(tenant_id=t1, job_id=job_id) is True
    assert ("icpe-media", f"tenants/{t1}/assets/{asset.id}/web.webp") not in store._objects
    assert ("icpe-media", f"tenants/{t1}/assets/{asset.id}/thumb.webp") not in store._objects

    async with open_tenant_session(t1, session_factory=factory) as s:
        a_row = await repo.get_asset(s, tenant_id=t1, asset_id=asset.id)
        j_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == job_id))
        ).scalar_one()
        assert a_row.derived_byte_size == 0
        assert j_row.status == "queued"
        # Reset next_retry_at so Attempt 2 can run immediately
        j_row.next_retry_at = None
        await s.commit()

    # Attempt 2 succeeds cleanly with exact derived_byte_size (no double-counting)
    assert await worker.process_job(tenant_id=t1, job_id=job_id) is True
    async with open_tenant_session(t1, session_factory=factory) as s:
        a_row = await repo.get_asset(s, tenant_id=t1, asset_id=asset.id)
        assert a_row.status == "ready"
        expected_derived = (
            a_row.variants_json["web"]["bytes"] + a_row.variants_json["thumb"]["bytes"]
        )
        assert a_row.derived_byte_size == expected_derived
        used_bytes, _ = await repo.get_tenant_usage_totals(s, tenant_id=t1)
        assert used_bytes == len(png) + expected_derived

    # Stale fencing token: complete_processing_job returns False and does not mutate asset
    async with open_tenant_session(t1, session_factory=factory) as s:
        stale_ok = await repo.complete_processing_job(
            s,
            tenant_id=t1,
            job_id=job_id,
            media_asset_id=asset.id,
            fencing_token=999,
            variants_json={},
            derived_byte_size=0,
            width=1,
            height=1,
        )
        assert stale_ok is False
        await s.rollback()

    async with open_tenant_session(t1, session_factory=factory) as s:
        a_row = await repo.get_asset(s, tenant_id=t1, asset_id=asset.id)
        assert a_row.derived_byte_size == expected_derived


@pytest.mark.asyncio
async def test_concurrent_worker_and_soft_delete_row_locking_consistency(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from icpe.services.media_service import MediaService

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = MediaRepository()
    t1 = f"ten-delrace-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Delete Race", status="active"))
        await s.commit()

    # Case 1: Worker enters final processing transaction (holding FOR UPDATE on MediaAsset)
    # and pauses during derived upload; concurrent delete_asset waits and archives after commit.
    worker_in_final_stage = asyncio.Event()
    allow_worker_finish = asyncio.Event()

    class CoordinatedStorage(InMemoryObjectStorage):
        async def put_bytes(
            self, *, bucket: str, object_key: str, data: bytes, content_type: str
        ) -> None:
            if object_key.endswith("/web.webp"):
                worker_in_final_stage.set()
                await asyncio.wait_for(allow_worker_finish.wait(), timeout=5.0)
            await super().put_bytes(
                bucket=bucket, object_key=object_key, data=data, content_type=content_type
            )

    store1 = CoordinatedStorage()
    svc1 = MediaService(storage=store1)
    png1 = _make_png_bytes(36, 36, (10, 80, 160))
    async with open_tenant_session(t1, session_factory=factory) as s:
        a1 = await svc1.upload_asset(s, tenant_id=t1, actor="ed-1", filename="r1.png", data=png1)
        j1_id = (
            await s.execute(
                select(MediaProcessingJob.id).where(MediaProcessingJob.media_asset_id == a1.id)
            )
        ).scalar_one()

    worker1 = MediaProcessingWorker(session_factory=factory, storage=store1, worker_id="w-race1")
    worker_task = asyncio.create_task(worker1.process_job(tenant_id=t1, job_id=j1_id))
    await asyncio.wait_for(worker_in_final_stage.wait(), timeout=5.0)

    async def _delete_concurrently() -> None:
        async with open_tenant_session(t1, session_factory=factory) as s:
            await svc1.delete_asset(s, tenant_id=t1, asset_id=a1.id, actor="ed-1")

    delete_task = asyncio.create_task(_delete_concurrently())
    await asyncio.sleep(0.05)
    assert not delete_task.done()  # Blocked on MediaAsset FOR UPDATE row lock
    allow_worker_finish.set()
    assert await worker_task is True
    await delete_task

    async with open_tenant_session(t1, session_factory=factory) as s:
        row1 = (await s.execute(select(MediaAsset).where(MediaAsset.id == a1.id))).scalar_one()
        assert row1.deleted_at is not None
        assert row1.status == "archived"
        used_bytes, used_count = await repo.get_tenant_usage_totals(s, tenant_id=t1)
        assert used_bytes == 0
        assert used_count == 0

    # Case 2: Concurrent delete_asset locks MediaAsset FOR UPDATE first; worker waits, then sees
    # deleted_at IS NOT NULL and aborts without writing derived objects to MinIO.
    store2 = InMemoryObjectStorage()
    svc2 = MediaService(storage=store2)
    png2 = _make_png_bytes(38, 38, (160, 40, 20))
    async with open_tenant_session(t1, session_factory=factory) as s:
        a2 = await svc2.upload_asset(s, tenant_id=t1, actor="ed-1", filename="r2.png", data=png2)
        j2_id = (
            await s.execute(
                select(MediaProcessingJob.id).where(MediaProcessingJob.media_asset_id == a2.id)
            )
        ).scalar_one()

    # Hold FOR UPDATE lock on a2 in a delete transaction while worker runs
    delete_locked = asyncio.Event()
    release_delete_tx = asyncio.Event()

    async def _hold_delete_lock_then_commit() -> None:
        async with open_tenant_session(t1, session_factory=factory) as s:
            locked_asset = await repo.get_asset(s, tenant_id=t1, asset_id=a2.id, for_update=True)
            delete_locked.set()
            await asyncio.wait_for(release_delete_tx.wait(), timeout=5.0)
            await repo.soft_delete_asset(s, tenant_id=t1, asset=locked_asset)
            await s.commit()

    del_tx_task = asyncio.create_task(_hold_delete_lock_then_commit())
    await asyncio.wait_for(delete_locked.wait(), timeout=5.0)

    worker2 = MediaProcessingWorker(session_factory=factory, storage=store2, worker_id="w-race2")
    worker2_task = asyncio.create_task(worker2.process_job(tenant_id=t1, job_id=j2_id))
    await asyncio.sleep(0.05)
    release_delete_tx.set()
    await del_tx_task
    assert await worker2_task is True

    assert ("icpe-media", f"tenants/{t1}/assets/{a2.id}/web.webp") not in store2._objects
    assert ("icpe-media", f"tenants/{t1}/assets/{a2.id}/thumb.webp") not in store2._objects
    async with open_tenant_session(t1, session_factory=factory) as s:
        row2 = (await s.execute(select(MediaAsset).where(MediaAsset.id == a2.id))).scalar_one()
        j2_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == j2_id))
        ).scalar_one()
        assert row2.deleted_at is not None
        assert row2.derived_byte_size == 0
        assert j2_row.status == "failed"
        assert j2_row.error_code == "asset_deleted"
        used_bytes, used_count = await repo.get_tenant_usage_totals(s, tenant_id=t1)
        assert used_bytes == 0
        assert used_count == 0


@pytest.mark.asyncio
async def test_ambiguous_minio_put_cleanup_retry_and_quota_consistency(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from icpe.integrations.object_storage import ObjectStorageError
    from icpe.services.media_service import MediaService

    class AmbiguousPutStorage(InMemoryObjectStorage):
        def __init__(self) -> None:
            super().__init__()
            self.fail_after_store_once = True
            self.fail_delete_once = False

        async def put_bytes(
            self, *, bucket: str, object_key: str, data: bytes, content_type: str
        ) -> None:
            await super().put_bytes(
                bucket=bucket, object_key=object_key, data=data, content_type=content_type
            )
            if self.fail_after_store_once and object_key.endswith("/thumb.webp"):
                self.fail_after_store_once = False
                raise ObjectStorageError("ambiguous timeout after thumb PUT")

        async def delete_object(self, *, bucket: str, object_key: str) -> None:
            if self.fail_delete_once and object_key.endswith("/thumb.webp"):
                self.fail_delete_once = False
                raise ObjectStorageError("cleanup delete failed")
            await super().delete_object(bucket=bucket, object_key=object_key)

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = MediaRepository()
    store = AmbiguousPutStorage()
    t1 = f"ten-ambig-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Ambiguous PUT", status="active"))
        await s.commit()

    png = _make_png_bytes(40, 40, (70, 130, 180))
    svc = MediaService(storage=store)
    async with open_tenant_session(t1, session_factory=factory) as s:
        asset = await svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="ambig.png", data=png
        )
        job_id = (
            await s.execute(
                select(MediaProcessingJob.id).where(MediaProcessingJob.media_asset_id == asset.id)
            )
        ).scalar_one()

    worker = MediaProcessingWorker(session_factory=factory, storage=store, worker_id="w-ambig")
    # Attempt 1: thumb.webp is stored before put_bytes raises -> both web & thumb cleaned up
    assert await worker.process_job(tenant_id=t1, job_id=job_id) is True
    assert ("icpe-media", f"tenants/{t1}/assets/{asset.id}/web.webp") not in store._objects
    assert ("icpe-media", f"tenants/{t1}/assets/{asset.id}/thumb.webp") not in store._objects

    async with open_tenant_session(t1, session_factory=factory) as s:
        j_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == job_id))
        ).scalar_one()
        a_row = await repo.get_asset(s, tenant_id=t1, asset_id=asset.id)
        assert j_row.status == "queued"
        assert a_row.derived_byte_size == 0
        # Simulate cleanup failure on next attempt: worker must not claim cleanup succeeded
        store.fail_after_store_once = True
        store.fail_delete_once = True
        j_row.next_retry_at = None
        await s.commit()

    assert await worker.process_job(tenant_id=t1, job_id=job_id) is True
    async with open_tenant_session(t1, session_factory=factory) as s:
        j_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == job_id))
        ).scalar_one()
        assert "cleanup incomplete" in (j_row.error_message or "")
        j_row.next_retry_at = None
        await s.commit()

    # Final retry succeeds with exact derived_byte_size and no double-counting
    assert await worker.process_job(tenant_id=t1, job_id=job_id) is True
    async with open_tenant_session(t1, session_factory=factory) as s:
        a_row = await repo.get_asset(s, tenant_id=t1, asset_id=asset.id)
        assert a_row.status == "ready"
        expected_derived = (
            a_row.variants_json["web"]["bytes"] + a_row.variants_json["thumb"]["bytes"]
        )
        assert a_row.derived_byte_size == expected_derived
        used_bytes, _ = await repo.get_tenant_usage_totals(s, tenant_id=t1)
        assert used_bytes == len(png) + expected_derived


@pytest.mark.asyncio
async def test_minio_object_storage_normalizes_sdk_and_transport_errors() -> None:
    from types import SimpleNamespace

    from minio.error import S3Error
    from urllib3.exceptions import ReadTimeoutError

    from icpe.integrations.object_storage import MinioObjectStorage, ObjectStorageError

    timeout_err = ReadTimeoutError(None, "/icpe-media/obj", "read timed out")  # type: ignore[arg-type]
    s3_err = S3Error(
        code="InternalError",
        message="s3 internal error",
        resource="/icpe-media/obj",
        request_id="req-1",
        host_id="host-1",
        response=SimpleNamespace(status=500),  # type: ignore[arg-type]
    )
    assert not isinstance(timeout_err, (OSError, RuntimeError))
    assert not isinstance(s3_err, (OSError, RuntimeError))

    class FailingMinioClient:
        def __init__(self, exc: BaseException) -> None:
            self._exc = exc

        def put_object(self, **_kw: object) -> None:
            raise self._exc

        def get_object(self, *_args: object) -> object:
            raise self._exc

        def remove_object(self, *_args: object) -> None:
            raise self._exc

        def stat_object(self, *_args: object) -> object:
            raise self._exc

        def presigned_get_object(self, **_kw: object) -> str:
            raise self._exc

    key = "tenants/t1/assets/med1/original.png"

    for raw_err in (timeout_err, s3_err):
        adapter = MinioObjectStorage(endpoint="localhost:9000", access_key="a", secret_key="b")
        adapter._build_client = lambda e=raw_err: FailingMinioClient(e)  # type: ignore[method-assign]

        with pytest.raises(ObjectStorageError) as put_exc:
            await adapter.put_bytes(
                bucket="icpe-media", object_key=key, data=b"x", content_type="image/png"
            )
        assert put_exc.value.__cause__ is raw_err

        with pytest.raises(ObjectStorageError) as get_exc:
            await adapter.get_bytes(bucket="icpe-media", object_key=key)
        assert get_exc.value.__cause__ is raw_err

        with pytest.raises(ObjectStorageError) as del_exc:
            await adapter.delete_object(bucket="icpe-media", object_key=key)
        assert del_exc.value.__cause__ is raw_err

        with pytest.raises(ObjectStorageError) as stat_exc:
            await adapter.object_exists(bucket="icpe-media", object_key=key)
        assert stat_exc.value.__cause__ is raw_err

        with pytest.raises(ObjectStorageError) as pre_exc:
            await adapter.presign_get(bucket="icpe-media", object_key=key, ttl_seconds=60)
        assert pre_exc.value.__cause__ is raw_err

    # asyncio.CancelledError must never be swallowed
    cancel_adapter = MinioObjectStorage(endpoint="localhost:9000", access_key="a", secret_key="b")
    cancel_adapter._build_client = lambda: FailingMinioClient(asyncio.CancelledError())  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        await cancel_adapter.put_bytes(
            bucket="icpe-media", object_key=key, data=b"x", content_type="image/png"
        )


@pytest.mark.asyncio
async def test_minio_adapter_ambiguous_put_transport_error_cleanup_and_retry(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from types import SimpleNamespace

    from minio.error import S3Error
    from urllib3.exceptions import ReadTimeoutError

    from icpe.integrations.object_storage import MinioObjectStorage
    from icpe.services.media_service import MediaService

    objects: dict[tuple[str, str], bytes] = {}
    state = {"fail_thumb_put_once": True, "fail_thumb_del_once": False}

    class MockResp:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def read(self) -> bytes:
            return self._payload

        def close(self) -> None:
            return None

        def release_conn(self) -> None:
            return None

    class MockMinioClient:
        def put_object(
            self,
            *,
            bucket_name: str,
            object_name: str,
            data: object,
            length: int,
            content_type: str,
        ) -> None:
            raw = data.read(length)  # type: ignore[attr-defined]
            objects[(bucket_name, object_name)] = raw
            if state["fail_thumb_put_once"] and object_name.endswith("/thumb.webp"):
                state["fail_thumb_put_once"] = False
                raise ReadTimeoutError(None, object_name, "ambiguous transport timeout")  # type: ignore[arg-type]

        def get_object(self, bucket_name: str, object_name: str) -> MockResp:
            return MockResp(objects[(bucket_name, object_name)])

        def remove_object(self, bucket_name: str, object_name: str) -> None:
            if state["fail_thumb_del_once"] and object_name.endswith("/thumb.webp"):
                state["fail_thumb_del_once"] = False
                raise S3Error(
                    code="InternalError",
                    message="delete failed",
                    resource=object_name,
                    request_id="req-del",
                    host_id="host-1",
                    response=SimpleNamespace(status=500),  # type: ignore[arg-type]
                )
            objects.pop((bucket_name, object_name), None)

        def presigned_get_object(
            self, *, bucket_name: str, object_name: str, expires: object
        ) -> str:
            return f"https://minio-test.local/{bucket_name}/{object_name}"

    adapter = MinioObjectStorage(endpoint="localhost:9000", access_key="a", secret_key="b")
    adapter._build_client = lambda: MockMinioClient()  # type: ignore[method-assign]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    repo = MediaRepository()
    t1 = f"ten-minio-sdk-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="SDK Norm", status="active"))
        await s.commit()

    # Upload and process a committed canonical asset first to verify it is never deleted
    svc = MediaService(storage=adapter)
    png_keep = _make_png_bytes(32, 32, (20, 40, 60))
    png_test = _make_png_bytes(44, 44, (120, 140, 160))
    state["fail_thumb_put_once"] = False
    async with open_tenant_session(t1, session_factory=factory) as s:
        keep_asset = await svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="keep.png", data=png_keep
        )
        keep_job_id = (
            await s.execute(
                select(MediaProcessingJob.id).where(
                    MediaProcessingJob.media_asset_id == keep_asset.id
                )
            )
        ).scalar_one()

    worker = MediaProcessingWorker(session_factory=factory, storage=adapter, worker_id="w-sdk")
    assert await worker.process_job(tenant_id=t1, job_id=keep_job_id) is True
    bucket = svc._settings.minio_bucket
    keep_web_key = (bucket, f"tenants/{t1}/assets/{keep_asset.id}/web.webp")
    keep_thumb_key = (bucket, f"tenants/{t1}/assets/{keep_asset.id}/thumb.webp")
    assert keep_web_key in objects and keep_thumb_key in objects

    # Now upload test asset and simulate ambiguous ReadTimeoutError after thumb.webp PUT
    state["fail_thumb_put_once"] = True
    async with open_tenant_session(t1, session_factory=factory) as s:
        asset = await svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="sdk.png", data=png_test
        )
        job_id = (
            await s.execute(
                select(MediaProcessingJob.id).where(MediaProcessingJob.media_asset_id == asset.id)
            )
        ).scalar_one()

    assert await worker.process_job(tenant_id=t1, job_id=job_id) is True
    assert (bucket, f"tenants/{t1}/assets/{asset.id}/web.webp") not in objects
    assert (bucket, f"tenants/{t1}/assets/{asset.id}/thumb.webp") not in objects
    assert keep_web_key in objects and keep_thumb_key in objects

    # Next attempt: simulate S3Error during cleanup -> incomplete cleanup reported accurately
    async with open_tenant_session(t1, session_factory=factory) as s:
        j_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == job_id))
        ).scalar_one()
        assert j_row.status == "queued"
        state["fail_thumb_put_once"] = True
        state["fail_thumb_del_once"] = True
        j_row.next_retry_at = None
        await s.commit()

    assert await worker.process_job(tenant_id=t1, job_id=job_id) is True
    async with open_tenant_session(t1, session_factory=factory) as s:
        j_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == job_id))
        ).scalar_one()
        assert "cleanup incomplete" in (j_row.error_message or "")
        j_row.next_retry_at = None
        await s.commit()

    # Final retry succeeds cleanly with accurate quota accounting
    assert await worker.process_job(tenant_id=t1, job_id=job_id) is True
    async with open_tenant_session(t1, session_factory=factory) as s:
        keep_row = await repo.get_asset(s, tenant_id=t1, asset_id=keep_asset.id)
        test_row = await repo.get_asset(s, tenant_id=t1, asset_id=asset.id)
        assert test_row.status == "ready"
        used_bytes, used_count = await repo.get_tenant_usage_totals(s, tenant_id=t1)
        assert used_count == 2
        assert used_bytes == (
            len(png_keep) + keep_row.derived_byte_size + len(png_test) + test_row.derived_byte_size
        )


@pytest.mark.asyncio
async def test_upload_ambiguous_original_put_cleans_up_orphan(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from urllib3.exceptions import ReadTimeoutError

    from icpe.integrations.object_storage import MinioObjectStorage, ObjectStorageError
    from icpe.services.media_service import MediaService

    objects: dict[tuple[str, str], bytes] = {}

    class AmbiguousOriginalClient:
        def put_object(
            self,
            *,
            bucket_name: str,
            object_name: str,
            data: object,
            length: int,
            content_type: str,
        ) -> None:
            objects[(bucket_name, object_name)] = data.read(length)  # type: ignore[attr-defined]
            raise ReadTimeoutError(None, object_name, "timeout after storing original")  # type: ignore[arg-type]

        def remove_object(self, bucket_name: str, object_name: str) -> None:
            objects.pop((bucket_name, object_name), None)

    adapter = MinioObjectStorage(endpoint="localhost:9000", access_key="a", secret_key="b")
    adapter._build_client = lambda: AmbiguousOriginalClient()  # type: ignore[method-assign]

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    t1 = f"ten-origamb-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Orig Ambig", status="active"))
        await s.commit()

    svc = MediaService(storage=adapter)
    png = _make_png_bytes(32, 32, (80, 90, 100))
    async with open_tenant_session(t1, session_factory=factory) as s:
        with pytest.raises(ObjectStorageError):
            await svc.upload_asset(s, tenant_id=t1, actor="ed-1", filename="orig.png", data=png)

    assert objects == {}
