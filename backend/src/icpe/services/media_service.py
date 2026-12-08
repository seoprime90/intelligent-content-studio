"""CP-05 Media Library service and bounded async image-processing worker."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from icpe.config import Settings, get_settings
from icpe.db.media_models import MediaAsset
from icpe.db.models import Tenant, new_id
from icpe.db.session import open_tenant_session
from icpe.integrations.object_storage import (
    ObjectStorageBackend,
    ObjectStorageError,
    build_asset_object_key,
)
from icpe.repositories.media import MediaRepository
from icpe.repositories.sites import SiteRepository
from icpe.repositories.wp_media import WordPressMediaRepository
from icpe.schemas.media import (
    MediaAssetListResponse,
    MediaAssetRead,
    MediaAssetUpdateRequest,
    WordPressMediaMappingRead,
)
from icpe.services.image_processing import (
    ImageValidationError,
    process_image_bounded,
    validate_image_bytes,
)

logger = logging.getLogger(__name__)


class MediaService:
    """Orchestrates tenant-isolated media uploads, quotas, presigned URLs, and lifecycle."""

    def __init__(
        self,
        *,
        storage: ObjectStorageBackend,
        media_repo: MediaRepository | None = None,
        site_repo: SiteRepository | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._storage = storage
        self._repo = media_repo or MediaRepository()
        self._site_repo = site_repo
        self._settings = settings or get_settings()

    async def _to_read(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        asset: MediaAsset,
        include_urls: bool = True,
        deduplicated: bool = False,
        include_mappings: bool = False,
    ) -> MediaAssetRead:
        usage_count = await self._repo.count_protected_usages(
            db, tenant_id=tenant_id, asset_id=asset.id
        )
        wp_mappings: list[WordPressMediaMappingRead] = []
        if include_mappings:
            raw_mappings = await WordPressMediaRepository().list_mappings_for_asset(
                db, tenant_id=tenant_id, media_asset_id=asset.id
            )
            wp_mappings = [
                WordPressMediaMappingRead(
                    id=m.id,
                    tenant_id=m.tenant_id,
                    site_id=m.site_id,
                    media_asset_id=m.media_asset_id,
                    wp_media_object_id=m.wp_media_object_id,
                    sha256_uploaded=m.sha256_uploaded,
                    wp_media_id=m.wp_media_id,
                    wp_source_url=m.wp_source_url,
                    wp_mime_type=m.wp_mime_type,
                    sync_status=m.sync_status,
                    last_error=m.last_error,
                    last_synced_at=m.last_synced_at,
                    created_at=m.created_at,
                    updated_at=m.updated_at,
                )
                for m in raw_mappings
            ]
        preview_url: str | None = None
        thumb_url: str | None = None
        if include_urls:
            ttl = self._settings.media_presigned_url_ttl_seconds
            variants = asset.variants_json or {}
            web_key = (
                variants.get("web", {}).get("key")
                if isinstance(variants.get("web"), dict)
                else None
            )
            thumb_key = (
                variants.get("thumb", {}).get("key")
                if isinstance(variants.get("thumb"), dict)
                else None
            )
            target_preview_key = str(web_key) if web_key else asset.original_object_key
            preview_url = await self._storage.presign_get(
                bucket=asset.storage_bucket,
                object_key=target_preview_key,
                ttl_seconds=ttl,
            )
            if thumb_key:
                thumb_url = await self._storage.presign_get(
                    bucket=asset.storage_bucket,
                    object_key=str(thumb_key),
                    ttl_seconds=ttl,
                )
        return MediaAssetRead(
            id=asset.id,
            tenant_id=asset.tenant_id,
            site_id=asset.site_id,
            sha256_original=asset.sha256_original,
            original_filename=asset.original_filename,
            mime_type=asset.mime_type,
            byte_size=asset.byte_size,
            derived_byte_size=int(asset.derived_byte_size),
            width=asset.width,
            height=asset.height,
            title=asset.title,
            alt_text=asset.alt_text,
            caption=asset.caption,
            category=asset.category,
            tags=list(asset.tags_json or []),
            status=asset.status,
            error_code=asset.error_code,
            error_message=asset.error_message,
            variants=dict(asset.variants_json or {}),
            preview_url=preview_url,
            thumb_url=thumb_url,
            usage_count=usage_count,
            deduplicated=deduplicated,
            wordpress_mappings=wp_mappings,
            created_at=asset.created_at,
            updated_at=asset.updated_at,
        )

    async def upload_asset(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        actor: str,
        filename: str,
        data: bytes,
        site_id: str | None = None,
        title: str = "",
        alt_text: str = "",
        caption: str = "",
        category: str = "general",
        tags: list[str] | None = None,
    ) -> MediaAssetRead:
        if site_id and self._site_repo is not None:
            await self._site_repo.get_site(db, tenant_id, site_id)

        try:
            mime_type, ext, width, height, sha256_original = await asyncio.to_thread(
                validate_image_bytes,
                data,
                max_upload_bytes=self._settings.media_max_upload_bytes,
                max_image_pixels=self._settings.media_max_image_pixels,
            )
        except ImageValidationError as exc:
            status_code = (
                status.HTTP_413_CONTENT_TOO_LARGE
                if exc.code == "file_too_large"
                else status.HTTP_422_UNPROCESSABLE_CONTENT
            )
            raise HTTPException(
                status_code=status_code,
                detail={"code": exc.code, "message": exc.message},
            ) from exc

        # Acquire tenant-scoped transaction lock before quota check & upload/insert so concurrent
        # uploads within the same tenant cannot race past byte/count quotas.
        await self._repo.acquire_tenant_quota_lock(db, tenant_id=tenant_id)

        # Fast-path tenant-scoped SHA-256 deduplication before quota check or MinIO write.
        existing = await self._repo.get_active_by_sha256(
            db, tenant_id=tenant_id, sha256_original=sha256_original
        )
        if existing is not None:
            return await self._to_read(db, tenant_id=tenant_id, asset=existing, deduplicated=True)

        # Enforce approved tenant-scoped quota policy (active assets only).
        used_bytes, used_count = await self._repo.get_tenant_usage_totals(db, tenant_id=tenant_id)
        if used_bytes + len(data) > self._settings.media_tenant_quota_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Tenant media storage byte quota exceeded.",
            )
        if used_count + 1 > self._settings.media_tenant_quota_count:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Tenant media asset count quota exceeded.",
            )

        asset_id = new_id("med")
        bucket = self._settings.minio_bucket
        object_key = build_asset_object_key(
            tenant_id=tenant_id, asset_id=asset_id, filename=f"original.{ext}"
        )
        safe_filename = Path(filename or f"upload.{ext}").name[:255]

        uploaded_object_key: str | None = object_key
        try:
            await self._storage.put_bytes(
                bucket=bucket,
                object_key=object_key,
                data=data,
                content_type=mime_type,
            )
            asset, created_new = await self._repo.create_asset_idempotent(
                db,
                asset_id=asset_id,
                tenant_id=tenant_id,
                site_id=site_id,
                sha256_original=sha256_original,
                original_filename=safe_filename,
                mime_type=mime_type,
                byte_size=len(data),
                width=width,
                height=height,
                storage_bucket=bucket,
                original_object_key=object_key,
                title=title.strip() or safe_filename,
                alt_text=alt_text.strip(),
                caption=caption.strip(),
                category=category.strip() or "general",
                tags=[t.strip() for t in (tags or []) if t.strip()],
            )

            if not created_new:
                # Concurrent upload lost to an existing canonical asset: remove only our own
                # newly uploaded object, never the canonical asset's object.
                await db.commit()
                try:
                    await self._storage.delete_object(bucket=bucket, object_key=object_key)
                except Exception:
                    logger.warning(
                        "Failed compensating cleanup for duplicate MinIO object tenant=%s key=%s",
                        tenant_id,
                        object_key,
                        exc_info=True,
                    )
                uploaded_object_key = None
                return await self._to_read(db, tenant_id=tenant_id, asset=asset, deduplicated=True)

            await self._repo.create_processing_job_with_dispatch(
                db, tenant_id=tenant_id, media_asset_id=asset.id
            )
            await self._repo.append_audit_event(
                db,
                tenant_id=tenant_id,
                media_asset_id=asset.id,
                actor=actor,
                action="upload",
                details_json={"mime_type": mime_type, "byte_size": len(data)},
            )
            await db.commit()
            uploaded_object_key = None
            return await self._to_read(db, tenant_id=tenant_id, asset=asset, deduplicated=False)
        except Exception:
            await db.rollback()
            if uploaded_object_key is not None:
                try:
                    await self._storage.delete_object(bucket=bucket, object_key=uploaded_object_key)
                except Exception:
                    logger.warning(
                        "Failed compensating MinIO cleanup after DB failure tenant=%s key=%s",
                        tenant_id,
                        uploaded_object_key,
                        exc_info=True,
                    )
            raise

    async def list_assets(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None = None,
        category: str | None = None,
        status_filter: str | None = None,
        query_text: str | None = None,
        limit: int = 24,
        offset: int = 0,
    ) -> MediaAssetListResponse:
        rows, total = await self._repo.list_assets(
            db,
            tenant_id=tenant_id,
            site_id=site_id,
            category=category,
            status_filter=status_filter,
            query_text=query_text,
            limit=limit,
            offset=offset,
        )
        items = [await self._to_read(db, tenant_id=tenant_id, asset=row) for row in rows]
        return MediaAssetListResponse(items=items, total=total, limit=limit, offset=offset)

    async def get_asset(self, db: AsyncSession, *, tenant_id: str, asset_id: str) -> MediaAssetRead:
        asset = await self._repo.get_asset(db, tenant_id=tenant_id, asset_id=asset_id)
        return await self._to_read(db, tenant_id=tenant_id, asset=asset, include_mappings=True)

    async def update_asset(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        actor: str,
        body: MediaAssetUpdateRequest,
    ) -> MediaAssetRead:
        asset = await self._repo.get_asset(
            db, tenant_id=tenant_id, asset_id=asset_id, for_update=True
        )
        if body.title is not None:
            asset.title = body.title.strip()
        if body.alt_text is not None:
            asset.alt_text = body.alt_text.strip()
        if body.caption is not None:
            asset.caption = body.caption.strip()
        if body.category is not None:
            asset.category = body.category.strip()
        if body.tags is not None:
            asset.tags_json = [t.strip() for t in body.tags if t.strip()]

        await self._repo.append_audit_event(
            db,
            tenant_id=tenant_id,
            media_asset_id=asset.id,
            actor=actor,
            action="metadata_update",
            details_json={"fields": list(body.model_dump(exclude_none=True).keys())},
        )
        await db.commit()
        await db.refresh(asset)
        return await self._to_read(db, tenant_id=tenant_id, asset=asset)

    async def delete_asset(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        actor: str,
    ) -> None:
        asset = await self._repo.get_asset(
            db, tenant_id=tenant_id, asset_id=asset_id, for_update=True
        )
        usages = await self._repo.count_protected_usages(db, tenant_id=tenant_id, asset_id=asset.id)
        if usages > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Media asset is referenced by {usages} active or approved article "
                    "revision(s) and cannot be deleted."
                ),
            )
        await self._repo.soft_delete_asset(db, tenant_id=tenant_id, asset=asset)
        await self._repo.append_audit_event(
            db,
            tenant_id=tenant_id,
            media_asset_id=asset.id,
            actor=actor,
            action="archive",
            details_json={"soft_deleted": True},
        )
        await db.commit()


class MediaProcessingWorker:
    """Bounded async image-processing worker for `media_processing_jobs`."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        storage: ObjectStorageBackend,
        worker_id: str = "media-proc-worker-1",
        settings: Settings | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._storage = storage
        self._worker_id = worker_id
        self._settings = settings or get_settings()
        self._repo = MediaRepository()
        self._semaphore = asyncio.Semaphore(self._settings.media_processing_max_concurrency)
        self._stopping = False
        self._stop_event: asyncio.Event | None = None

    def stop(self) -> None:
        self._stopping = True
        if self._stop_event is not None:
            self._stop_event.set()

    async def run_forever(self, *, poll_interval_seconds: float = 10.0) -> None:
        self._stopping = False
        self._stop_event = asyncio.Event()
        while not self._stopping:
            await self.poll_once()
            if self._stopping:
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_interval_seconds)
            except TimeoutError:
                continue

    async def poll_once(self) -> int:
        if self._stopping:
            return 0
        async with self._session_factory() as db:
            due = await self._repo.list_due_dispatch(db, limit=10)
        processed = 0
        for job_id, tenant_id in due:
            if self._stopping:
                break
            if await self.process_job(tenant_id=tenant_id, job_id=job_id):
                processed += 1
        return processed

    async def _cleanup_keys(self, *, bucket: str, keys: list[str], tenant_id: str) -> list[str]:
        failed_keys: list[str] = []
        for key in keys:
            try:
                await self._storage.delete_object(bucket=bucket, object_key=key)
            except Exception:
                failed_keys.append(key)
                logger.warning(
                    "Failed compensating MinIO cleanup for derived object tenant=%s key=%s",
                    tenant_id,
                    key,
                    exc_info=True,
                )
        return failed_keys

    async def process_job(self, *, tenant_id: str, job_id: str) -> bool:
        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            job = await self._repo.claim_processing_job(
                db, tenant_id=tenant_id, job_id=job_id, worker_id=self._worker_id
            )
            if job is None:
                return False
            fencing_token = int(job.fencing_token)
            attempt_count = int(job.attempt_count)
            max_attempts = int(job.max_attempts)
            asset_id = job.media_asset_id
            _, asset = await self._repo.get_job_and_asset_for_processing(
                db, tenant_id=tenant_id, job_id=job_id, media_asset_id=asset_id
            )
            if asset is None or asset.status == "deleting":
                await db.rollback()
                return False
            if asset.deleted_at is not None:
                await self._repo.fail_processing_job(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    media_asset_id=asset_id,
                    fencing_token=fencing_token,
                    attempt_count=attempt_count,
                    max_attempts=max_attempts,
                    error_code="asset_deleted",
                    error_message="Media asset was deleted before processing.",
                    retryable=False,
                )
                await db.commit()
                return True
            bucket = asset.storage_bucket
            orig_key = asset.original_object_key
            await db.commit()

        # Perform MinIO download and Pillow EXIF-strip/WebP encoding lock-free.
        try:
            raw_bytes = await self._storage.get_bytes(bucket=bucket, object_key=orig_key)
            result = await process_image_bounded(
                raw_bytes,
                semaphore=self._semaphore,
                max_upload_bytes=self._settings.media_max_upload_bytes,
                max_image_pixels=self._settings.media_max_image_pixels,
            )
            web_key = build_asset_object_key(
                tenant_id=tenant_id, asset_id=asset_id, filename="web.webp"
            )
            thumb_key = build_asset_object_key(
                tenant_id=tenant_id, asset_id=asset_id, filename="thumb.webp"
            )
            derived_bytes = len(result.web_bytes) + len(result.thumb_bytes)
            variants: dict[str, Any] = {
                "web": {"key": web_key, "bytes": len(result.web_bytes), "mime_type": "image/webp"},
                "thumb": {
                    "key": thumb_key,
                    "bytes": len(result.thumb_bytes),
                    "mime_type": "image/webp",
                },
            }
        except ImageValidationError as exc:
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                await self._repo.fail_processing_job(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    media_asset_id=asset_id,
                    fencing_token=fencing_token,
                    attempt_count=attempt_count,
                    max_attempts=max_attempts,
                    error_code=exc.code,
                    error_message=exc.message,
                    retryable=False,
                )
                await db.commit()
            return True
        except (ObjectStorageError, OSError, RuntimeError) as exc:
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                await self._repo.fail_processing_job(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    media_asset_id=asset_id,
                    fencing_token=fencing_token,
                    attempt_count=attempt_count,
                    max_attempts=max_attempts,
                    error_code="media_processing_error",
                    error_message=str(exc),
                    retryable=True,
                )
                await db.commit()
            return True

        # Serialize derived-byte quota check, fencing-token validation, MinIO derived writes,
        # and DB completion under the tenant quota lock so concurrent jobs cannot exceed quota.
        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            await self._repo.acquire_tenant_quota_lock(db, tenant_id=tenant_id)
            current_job, current_asset = await self._repo.get_job_and_asset_for_processing(
                db, tenant_id=tenant_id, job_id=job_id, media_asset_id=asset_id
            )
            if (
                current_job is None
                or current_job.status != "running"
                or int(current_job.fencing_token) != fencing_token
            ):
                await db.rollback()
                return False

            if current_asset is None or current_asset.status == "deleting":
                await db.rollback()
                return False
            if current_asset.deleted_at is not None:
                await self._repo.fail_processing_job(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    media_asset_id=asset_id,
                    fencing_token=fencing_token,
                    attempt_count=attempt_count,
                    max_attempts=max_attempts,
                    error_code="asset_deleted",
                    error_message="Media asset was deleted during processing.",
                    retryable=False,
                )
                await db.commit()
                return True

            used_bytes, _ = await self._repo.get_tenant_usage_totals(db, tenant_id=tenant_id)
            delta_bytes = derived_bytes - int(current_asset.derived_byte_size)
            if used_bytes + delta_bytes > self._settings.media_tenant_quota_bytes:
                await self._repo.fail_processing_job(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    media_asset_id=asset_id,
                    fencing_token=fencing_token,
                    attempt_count=attempt_count,
                    max_attempts=max_attempts,
                    error_code="tenant_quota_exceeded",
                    error_message="Tenant media storage byte quota exceeded by derived variants.",
                    retryable=False,
                )
                await db.commit()
                return True

            existing_variant_keys = {
                str(v["key"])
                for v in (current_asset.variants_json or {}).values()
                if isinstance(v, dict) and v.get("key")
            }
            attempted_keys: list[str] = []
            try:
                if web_key not in existing_variant_keys:
                    attempted_keys.append(web_key)
                await self._storage.put_bytes(
                    bucket=bucket,
                    object_key=web_key,
                    data=result.web_bytes,
                    content_type="image/webp",
                )
                if thumb_key not in existing_variant_keys:
                    attempted_keys.append(thumb_key)
                await self._storage.put_bytes(
                    bucket=bucket,
                    object_key=thumb_key,
                    data=result.thumb_bytes,
                    content_type="image/webp",
                )
            except (ObjectStorageError, OSError, RuntimeError) as exc:
                failed_cleanup = await self._cleanup_keys(
                    bucket=bucket, keys=attempted_keys, tenant_id=tenant_id
                )
                err_msg = str(exc)
                if failed_cleanup:
                    err_msg = f"{err_msg} (cleanup incomplete for: {', '.join(failed_cleanup)})"
                await self._repo.fail_processing_job(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    media_asset_id=asset_id,
                    fencing_token=fencing_token,
                    attempt_count=attempt_count,
                    max_attempts=max_attempts,
                    error_code="media_processing_error",
                    error_message=err_msg,
                    retryable=True,
                )
                await db.commit()
                return True

            try:
                ok = await self._repo.complete_processing_job(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    media_asset_id=asset_id,
                    fencing_token=fencing_token,
                    variants_json=variants,
                    derived_byte_size=derived_bytes,
                    width=result.width,
                    height=result.height,
                )
                if ok:
                    await self._repo.append_audit_event(
                        db,
                        tenant_id=tenant_id,
                        media_asset_id=asset_id,
                        actor=self._worker_id,
                        action="process",
                        details_json={
                            "width": result.width,
                            "height": result.height,
                            "derived_byte_size": derived_bytes,
                        },
                    )
                    await db.commit()
                else:
                    await db.rollback()
                    await self._cleanup_keys(
                        bucket=bucket, keys=attempted_keys, tenant_id=tenant_id
                    )
                    return False
            except Exception:
                await db.rollback()
                await self._cleanup_keys(bucket=bucket, keys=attempted_keys, tenant_id=tenant_id)
                raise
        return True


class MediaRetentionSweeper:
    """Tenant-scoped, lease-fenced retention and orphan cleanup sweeper for `media_assets`."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        storage: ObjectStorageBackend,
        worker_id: str = "media-sweeper-1",
        settings: Settings | None = None,
        lease_seconds: int = 120,
    ) -> None:
        self._session_factory = session_factory
        self._storage = storage
        self._worker_id = worker_id
        self._settings = settings or get_settings()
        self._lease_seconds = lease_seconds
        self._repo = MediaRepository()
        self._stopping = False
        self._stop_event: asyncio.Event | None = None

    def stop(self) -> None:
        self._stopping = True
        if self._stop_event is not None:
            self._stop_event.set()

    async def run_forever(self, *, poll_interval_seconds: float = 300.0) -> None:
        self._stopping = False
        self._stop_event = asyncio.Event()
        while not self._stopping:
            await self.sweep_once()
            if self._stopping:
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_interval_seconds)
            except TimeoutError:
                continue

    def _cutoffs(self, ts: datetime) -> tuple[datetime, datetime, datetime, datetime]:
        failed_cutoff = ts - timedelta(hours=24)
        deleted_cutoff = ts - timedelta(days=self._settings.media_soft_delete_retention_days)
        stale_deleting_cutoff = ts - timedelta(seconds=self._lease_seconds)
        orphan_cutoff = ts - timedelta(hours=24)
        return failed_cutoff, deleted_cutoff, stale_deleting_cutoff, orphan_cutoff

    async def sweep_once(self, *, now: datetime | None = None, limit_per_tenant: int = 25) -> int:
        if self._stopping:
            return 0
        ts = now or datetime.now(UTC)
        failed_cutoff, deleted_cutoff, stale_deleting_cutoff, orphan_cutoff = self._cutoffs(ts)
        async with self._session_factory() as db:
            tenant_ids = list(
                (await db.execute(select(Tenant.id).where(Tenant.status == "active")))
                .scalars()
                .all()
            )

        purged = 0
        for tenant_id in tenant_ids:
            if self._stopping:
                break
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                candidate_ids = await self._repo.find_tenant_sweep_candidates(
                    db,
                    tenant_id=tenant_id,
                    failed_cutoff=failed_cutoff,
                    deleted_cutoff=deleted_cutoff,
                    stale_deleting_cutoff=stale_deleting_cutoff,
                    orphan_cutoff=orphan_cutoff,
                    limit=limit_per_tenant,
                )
            for asset_id in candidate_ids:
                if self._stopping:
                    break
                if await self.sweep_asset(tenant_id=tenant_id, asset_id=asset_id, now=ts):
                    purged += 1
        return purged

    async def sweep_asset(
        self, *, tenant_id: str, asset_id: str, now: datetime | None = None
    ) -> bool:
        ts = now or datetime.now(UTC)
        failed_cutoff, deleted_cutoff, stale_deleting_cutoff, orphan_cutoff = self._cutoffs(ts)
        lease_tag = f"sweep:{self._worker_id}:{uuid.uuid4().hex[:8]}"

        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            claimed = await self._repo.claim_asset_for_sweep(
                db,
                tenant_id=tenant_id,
                asset_id=asset_id,
                lease_tag=lease_tag,
                failed_cutoff=failed_cutoff,
                deleted_cutoff=deleted_cutoff,
                stale_deleting_cutoff=stale_deleting_cutoff,
                orphan_cutoff=orphan_cutoff,
                now=ts,
            )
            if claimed is None:
                return False
            asset, keys_to_delete, prev_status = claimed
            bucket = asset.storage_bucket
            await db.commit()

        # Perform MinIO deletions outside any database transaction or row lock.
        failed_keys: list[str] = []
        for key in keys_to_delete:
            try:
                await self._storage.delete_object(bucket=bucket, object_key=key)
            except Exception:
                failed_keys.append(key)
                logger.warning(
                    "Sweeper failed to delete MinIO object tenant=%s asset=%s key=%s",
                    tenant_id,
                    asset_id,
                    key,
                    exc_info=True,
                )

        if failed_keys:
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                await self._repo.record_sweep_partial_failure(
                    db,
                    tenant_id=tenant_id,
                    asset_id=asset_id,
                    lease_tag=lease_tag,
                    failed_keys=failed_keys,
                    now=ts,
                )
                await db.commit()
            return False

        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            purged = await self._repo.finalize_asset_purge(
                db,
                tenant_id=tenant_id,
                asset_id=asset_id,
                lease_tag=lease_tag,
                actor=self._worker_id,
                details_json={
                    "previous_status": prev_status,
                    "purged_keys": keys_to_delete,
                },
            )
            await db.commit()
            return purged
