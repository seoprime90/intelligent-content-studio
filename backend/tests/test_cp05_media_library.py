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
