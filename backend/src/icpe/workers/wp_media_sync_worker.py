"""Independent async worker for idempotent, SSRF-guarded WordPress media uploads."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import signal
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from icpe.config import get_settings
from icpe.db.session import get_session_factory, open_tenant_session
from icpe.integrations.object_storage import ObjectStorageBackend, ObjectStorageError
from icpe.integrations.wordpress_media_adapter import WordPressMediaAdapter
from icpe.repositories.base import EntityNotFoundError
from icpe.repositories.media import MediaRepository
from icpe.repositories.sites import SiteRepository
from icpe.repositories.wp_capabilities import WordPressCapabilityRepository
from icpe.repositories.wp_media import WordPressMediaRepository
from icpe.security.network import SSRFError
from icpe.security.secrets import CredentialVault, build_credential_vault
from icpe.services.wp_media_service import WP_MEDIA_SYNC_WAKEUP_CHANNEL
from icpe.services.wp_wakeup import WordPressWakeupBus

logger = logging.getLogger(__name__)


class WordPressMediaSyncWorker:
    """Async PostgreSQL-backed worker for `/wp/v2/media` upload & read-back verification."""

    def __init__(
        self,
        *,
        storage: ObjectStorageBackend,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        worker_id: str | None = None,
        lease_seconds: int = 120,
        heartbeat_seconds: float = 30.0,
        poll_interval_seconds: float = 15.0,
        reconcile_interval_seconds: float = 60.0,
        wakeup_bus: WordPressWakeupBus | None = None,
        adapter_factory: Callable[..., WordPressMediaAdapter] | None = None,
        credential_vault: CredentialVault | None = None,
    ) -> None:
        self._storage = storage
        self._session_factory = session_factory or get_session_factory()
        self.worker_id = worker_id or f"wp-media-worker-{uuid.uuid4().hex[:12]}"
        self.lease_seconds = lease_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.reconcile_interval_seconds = reconcile_interval_seconds
        self._wakeup_bus = wakeup_bus or WordPressWakeupBus(channel=WP_MEDIA_SYNC_WAKEUP_CHANNEL)
        self._adapter_factory = adapter_factory or self._default_adapter_factory
        self._media_repo = MediaRepository()
        self._wp_media_repo = WordPressMediaRepository()
        settings = get_settings()
        vault = credential_vault or build_credential_vault(
            key=settings.icpe_credential_encryption_key,
            icpe_env=settings.icpe_env,
        )
        self._site_repo = SiteRepository(vault)
        self._cap_repo = WordPressCapabilityRepository()
        self._stopping = False
        self._stop_event: asyncio.Event | None = None
        self._in_flight: set[asyncio.Task[bool]] = set()

    @staticmethod
    def _default_adapter_factory(
        *,
        base_url: str,
        username: str,
        app_password: str,
        verify_ssl: bool,
    ) -> WordPressMediaAdapter:
        return WordPressMediaAdapter(
            base_url=base_url,
            username=username,
            app_password=app_password,
            verify_ssl=verify_ssl,
        )

    async def _heartbeat_loop(
        self,
        *,
        tenant_id: str,
        job_id: str,
        fencing_token: int,
    ) -> None:
        while not self._stopping:
            await asyncio.sleep(self.heartbeat_seconds)
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                renewed = await self._wp_media_repo.renew_lease(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    worker_id=self.worker_id,
                    fencing_token=fencing_token,
                    lease_seconds=self.lease_seconds,
                )
                await db.commit()
                if not renewed:
                    return

    async def _fail_fenced(
        self,
        *,
        tenant_id: str,
        job_id: str,
        fencing_token: int,
        site_id: str,
        media_asset_id: str,
        sha256_uploaded: str,
        new_status: str,
        mapping_status: str,
        error_code: str,
        error_message: str,
        wp_media_object_id: str | None = None,
        wp_media_id: str | None = None,
        next_retry_at: datetime | None = None,
        dispatch_status: str = "done",
    ) -> bool:
        completed_at = datetime.now(UTC) if new_status in ("failed", "requires_attention") else None
        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            ok = await self._wp_media_repo.transition_job(
                db,
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status=new_status,
                dispatch_status=dispatch_status,
                wp_media_id=wp_media_id,
                error_code=error_code,
                error_message=error_message,
                next_retry_at=next_retry_at,
                completed_at=completed_at,
            )
            if ok:
                if wp_media_object_id is not None:
                    await self._wp_media_repo.finalize_media_object(
                        db,
                        tenant_id=tenant_id,
                        object_id=wp_media_object_id,
                        sync_status=mapping_status,
                        wp_media_id=wp_media_id,
                        last_error=error_message,
                        expected_job_id=job_id,
                        expected_fencing_token=fencing_token,
                    )
                await self._wp_media_repo.upsert_mapping(
                    db,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    media_asset_id=media_asset_id,
                    wp_media_object_id=wp_media_object_id,
                    sha256_uploaded=sha256_uploaded,
                    sync_status=mapping_status,
                    wp_media_id=wp_media_id,
                    last_error=error_message,
                )
            await db.commit()
            return ok

    async def process_job(self, *, tenant_id: str, job_id: str) -> bool:
        """Claim and execute a single `(tenant_id, job_id)` under `FORCE RLS` + fencing."""
        if self._stopping:
            return False

        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            job = await self._wp_media_repo.claim_job_for_tenant(
                db,
                tenant_id=tenant_id,
                job_id=job_id,
                worker_id=self.worker_id,
                lease_seconds=self.lease_seconds,
            )
            if job is None:
                await db.rollback()
                return False
            fencing_token = int(job.fencing_token)
            site_id = job.site_id
            media_asset_id = job.media_asset_id
            attempt_count = int(job.attempt_count)
            max_attempts = int(job.max_attempts)
            approved_by = job.approved_by or "system"
            await db.commit()

        heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
            )
        )
        try:
            # 1. Load domain records and validate readiness without holding DB locks during I/O.
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                site = await self._site_repo.get_site(db, tenant_id, site_id)
                integration = await self._site_repo.get_integration(
                    db, tenant_id=tenant_id, site_id=site_id, provider="wordpress"
                )
                capability = await self._cap_repo.get_by_site(
                    db, tenant_id=tenant_id, site_id=site_id
                )
                try:
                    asset = await self._media_repo.get_asset(
                        db, tenant_id=tenant_id, asset_id=media_asset_id
                    )
                except EntityNotFoundError:
                    asset = None

                if asset is None or asset.deleted_at is not None or asset.status != "ready":
                    await self._wp_media_repo.transition_job(
                        db,
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="failed",
                        dispatch_status="done",
                        error_code="media_asset_not_ready",
                        error_message="Media asset is missing, deleted, or not ready.",
                        completed_at=datetime.now(UTC),
                    )
                    await db.commit()
                    return True

                sha256_fallback = asset.sha256_original
                if integration is None or integration.status != "connected":
                    await self._fail_fenced(
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        site_id=site_id,
                        media_asset_id=media_asset_id,
                        sha256_uploaded=sha256_fallback,
                        new_status="failed",
                        mapping_status="failed",
                        error_code="wordpress_not_connected",
                        error_message="WordPress integration is not connected.",
                    )
                    return True

                if capability is not None and not capability.media_upload_supported:
                    await self._fail_fenced(
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        site_id=site_id,
                        media_asset_id=media_asset_id,
                        sha256_uploaded=sha256_fallback,
                        new_status="failed",
                        mapping_status="failed",
                        error_code="wp_media_upload_unsupported",
                        error_message="WordPress site does not support /wp/v2/media uploads.",
                    )
                    return True

                existing_mapping = await self._wp_media_repo.get_mapping_by_asset(
                    db, tenant_id=tenant_id, site_id=site_id, media_asset_id=media_asset_id
                )
                if (
                    existing_mapping is not None
                    and existing_mapping.sync_status == "synced"
                    and existing_mapping.wp_media_id
                    and existing_mapping.wp_source_url
                ):
                    await self._wp_media_repo.transition_job(
                        db,
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="completed",
                        dispatch_status="done",
                        wp_media_id=existing_mapping.wp_media_id,
                        completed_at=datetime.now(UTC),
                    )
                    await db.commit()
                    return True

                variants = asset.variants_json or {}
                web_variant = variants.get("web") if isinstance(variants.get("web"), dict) else None
                if web_variant and web_variant.get("key"):
                    object_key = str(web_variant["key"])
                    upload_mime = str(web_variant.get("mime_type") or "image/webp")
                    stem = Path(asset.original_filename).stem or asset.id
                    upload_filename = f"{stem}.webp"
                else:
                    object_key = asset.original_object_key
                    upload_mime = asset.mime_type
                    upload_filename = asset.original_filename

                bucket = asset.storage_bucket
                title = asset.title or Path(asset.original_filename).stem
                alt_text = asset.alt_text
                caption = asset.caption

                config = integration.config_json or {}
                creds = self._site_repo.decrypt_credentials(integration)
                base_url = str(config.get("base_url") or site.base_url).strip().rstrip("/")
                username = str(creds.get("username") or config.get("username") or "")
                app_password = str(creds.get("app_password") or "")
                verify_ssl = bool(config.get("verify_ssl", True))

            # 2. Download image bytes from MinIO lock-free.
            try:
                upload_bytes = await self._storage.get_bytes(bucket=bucket, object_key=object_key)
            except (ObjectStorageError, OSError) as exc:
                retryable = attempt_count < max_attempts
                next_retry = (
                    datetime.now(UTC) + timedelta(seconds=15 * (2 ** max(0, attempt_count - 1)))
                    if retryable
                    else None
                )
                await self._fail_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    site_id=site_id,
                    media_asset_id=media_asset_id,
                    sha256_uploaded=sha256_fallback,
                    new_status="queued" if retryable else "failed",
                    mapping_status="pending" if retryable else "failed",
                    dispatch_status="queued" if retryable else "done",
                    error_code="minio_read_error",
                    error_message=str(exc),
                    next_retry_at=next_retry,
                )
                return True

            sha256_uploaded = hashlib.sha256(upload_bytes).hexdigest()

            # 3. Canonical tenant+site+SHA-256 deduplication & upload-slot claim.
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                media_obj, obj_state = await self._wp_media_repo.acquire_or_get_media_object(
                    db,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    sha256_uploaded=sha256_uploaded,
                    job_id=job_id,
                    fencing_token=fencing_token,
                )
                media_object_id = media_obj.id

                if obj_state == "stale":
                    await db.rollback()
                    return False

                if obj_state == "synced":
                    now = datetime.now(UTC)
                    ok = await self._wp_media_repo.transition_job(
                        db,
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="completed",
                        dispatch_status="done",
                        wp_media_id=media_obj.wp_media_id,
                        completed_at=now,
                    )
                    if ok:
                        await self._wp_media_repo.upsert_mapping(
                            db,
                            tenant_id=tenant_id,
                            site_id=site_id,
                            media_asset_id=media_asset_id,
                            wp_media_object_id=media_object_id,
                            sha256_uploaded=sha256_uploaded,
                            sync_status="synced",
                            wp_media_id=media_obj.wp_media_id,
                            wp_source_url=media_obj.wp_source_url,
                            wp_mime_type=media_obj.wp_mime_type or upload_mime,
                            last_error=None,
                            last_synced_at=media_obj.last_synced_at or now,
                        )
                        await self._wp_media_repo.record_audit_event(
                            db,
                            tenant_id=tenant_id,
                            media_asset_id=media_asset_id,
                            actor=approved_by,
                            action="wp_upload",
                            details={
                                "site_id": site_id,
                                "wp_media_id": media_obj.wp_media_id,
                                "wp_media_object_id": media_object_id,
                                "sha256_uploaded": sha256_uploaded,
                                "deduplicated": True,
                            },
                        )
                    await db.commit()
                    return True

                if obj_state == "requires_attention":
                    ok = await self._wp_media_repo.transition_job(
                        db,
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="requires_attention",
                        dispatch_status="done",
                        wp_media_id=media_obj.wp_media_id,
                        error_code="wp_media_requires_attention",
                        error_message=(
                            media_obj.last_error
                            or "Canonical WordPress media object requires manual resolution."
                        ),
                        completed_at=datetime.now(UTC),
                    )
                    if ok:
                        await self._wp_media_repo.upsert_mapping(
                            db,
                            tenant_id=tenant_id,
                            site_id=site_id,
                            media_asset_id=media_asset_id,
                            wp_media_object_id=media_object_id,
                            sha256_uploaded=sha256_uploaded,
                            sync_status="requires_attention",
                            wp_media_id=media_obj.wp_media_id,
                            last_error=media_obj.last_error,
                        )
                    await db.commit()
                    return True

                if obj_state == "in_flight":
                    next_check = datetime.now(UTC) + timedelta(seconds=5)
                    ok = await self._wp_media_repo.transition_job(
                        db,
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="queued",
                        dispatch_status="queued",
                        next_retry_at=next_check,
                    )
                    if ok:
                        await self._wp_media_repo.upsert_mapping(
                            db,
                            tenant_id=tenant_id,
                            site_id=site_id,
                            media_asset_id=media_asset_id,
                            wp_media_object_id=media_object_id,
                            sha256_uploaded=sha256_uploaded,
                            sync_status="pending",
                            last_error=None,
                        )
                    await db.commit()
                    return True

                await self._wp_media_repo.upsert_mapping(
                    db,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    media_asset_id=media_asset_id,
                    wp_media_object_id=media_object_id,
                    sha256_uploaded=sha256_uploaded,
                    sync_status="uploading",
                    last_error=None,
                )
                await db.commit()

            # 4. Upload to WordPress via SSRF-guarded adapter (lock-free).
            adapter = self._adapter_factory(
                base_url=base_url,
                username=username,
                app_password=app_password,
                verify_ssl=verify_ssl,
            )
            try:
                upload_res = await adapter.upload_media(
                    filename=upload_filename,
                    content_type=upload_mime,
                    data=upload_bytes,
                    title=title,
                    alt_text=alt_text,
                    caption=caption,
                )
            except SSRFError as exc:
                await self._fail_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    site_id=site_id,
                    media_asset_id=media_asset_id,
                    wp_media_object_id=media_object_id,
                    sha256_uploaded=sha256_uploaded,
                    new_status="failed",
                    mapping_status="failed",
                    error_code="ssrf_blocked",
                    error_message=str(exc),
                )
                return True
            except httpx.HTTPStatusError as exc:
                status_code = exc.response.status_code
                if status_code in (400, 401, 403, 404, 413, 415):
                    await self._fail_fenced(
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        site_id=site_id,
                        media_asset_id=media_asset_id,
                        wp_media_object_id=media_object_id,
                        sha256_uploaded=sha256_uploaded,
                        new_status="failed",
                        mapping_status="failed",
                        error_code="wp_media_upload_rejected",
                        error_message=f"WordPress rejected media upload (HTTP {status_code}).",
                    )
                else:
                    await self._fail_fenced(
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        site_id=site_id,
                        media_asset_id=media_asset_id,
                        wp_media_object_id=media_object_id,
                        sha256_uploaded=sha256_uploaded,
                        new_status="requires_attention",
                        mapping_status="requires_attention",
                        error_code="unknown_media_upload_outcome",
                        error_message=(
                            f"Ambiguous WordPress media upload response (HTTP {status_code}); "
                            "manual verification required to prevent duplicate media."
                        ),
                    )
                return True
            except (httpx.HTTPError, ValueError) as exc:
                await self._fail_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    site_id=site_id,
                    media_asset_id=media_asset_id,
                    wp_media_object_id=media_object_id,
                    sha256_uploaded=sha256_uploaded,
                    new_status="requires_attention",
                    mapping_status="requires_attention",
                    error_code="unknown_media_upload_outcome",
                    error_message=(
                        f"Ambiguous WordPress media upload outcome ({type(exc).__name__}): {exc}"
                    ),
                )
                return True

            # 5. Mandatory `context=edit` read-back verification.
            try:
                verified = await adapter.get_media_edit_context(wp_media_id=upload_res.wp_media_id)
            except (SSRFError, httpx.HTTPError, ValueError) as exc:
                await self._fail_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    site_id=site_id,
                    media_asset_id=media_asset_id,
                    wp_media_object_id=media_object_id,
                    sha256_uploaded=sha256_uploaded,
                    new_status="requires_attention",
                    mapping_status="requires_attention",
                    wp_media_id=upload_res.wp_media_id,
                    error_code="media_readback_failed",
                    error_message=(
                        f"WordPress media {upload_res.wp_media_id} read-back verification failed: "
                        f"{exc}"
                    ),
                )
                return True

            if verified is None or verified.wp_media_id != upload_res.wp_media_id:
                await self._fail_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    site_id=site_id,
                    media_asset_id=media_asset_id,
                    wp_media_object_id=media_object_id,
                    sha256_uploaded=sha256_uploaded,
                    new_status="requires_attention",
                    mapping_status="requires_attention",
                    wp_media_id=upload_res.wp_media_id,
                    error_code="media_readback_failed",
                    error_message=(
                        f"WordPress media {upload_res.wp_media_id} could not be verified on "
                        "context=edit read-back."
                    ),
                )
                return True

            # 6. Persist verified object + mapping + complete job atomically under fencing token.
            now = datetime.now(UTC)
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                finalized = await self._wp_media_repo.finalize_media_object(
                    db,
                    tenant_id=tenant_id,
                    object_id=media_object_id,
                    sync_status="synced",
                    wp_media_id=verified.wp_media_id,
                    wp_source_url=verified.source_url,
                    wp_mime_type=verified.mime_type or upload_mime,
                    last_error=None,
                    last_synced_at=now,
                    expected_job_id=job_id,
                    expected_fencing_token=fencing_token,
                )
                if finalized is None:
                    await db.rollback()
                    return False

                ok = await self._wp_media_repo.transition_job(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    new_status="completed",
                    dispatch_status="done",
                    wp_media_id=verified.wp_media_id,
                    completed_at=now,
                )
                if not ok:
                    await db.rollback()
                    return False

                await self._wp_media_repo.upsert_mapping(
                    db,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    media_asset_id=media_asset_id,
                    wp_media_object_id=media_object_id,
                    sha256_uploaded=sha256_uploaded,
                    sync_status="synced",
                    wp_media_id=verified.wp_media_id,
                    wp_source_url=verified.source_url,
                    wp_mime_type=verified.mime_type or upload_mime,
                    last_error=None,
                    last_synced_at=now,
                )
                await self._wp_media_repo.propagate_synced_object_to_mappings(
                    db,
                    tenant_id=tenant_id,
                    object_id=media_object_id,
                    wp_media_id=verified.wp_media_id,
                    wp_source_url=verified.source_url,
                    wp_mime_type=verified.mime_type or upload_mime,
                    last_synced_at=now,
                )
                await self._wp_media_repo.record_audit_event(
                    db,
                    tenant_id=tenant_id,
                    media_asset_id=media_asset_id,
                    actor=approved_by,
                    action="wp_upload",
                    details={
                        "site_id": site_id,
                        "wp_media_id": verified.wp_media_id,
                        "wp_media_object_id": media_object_id,
                        "sha256_uploaded": sha256_uploaded,
                        "deduplicated": False,
                    },
                )
                await db.commit()
            return True
        finally:
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task

    async def poll_once(self) -> int:
        if self._stopping:
            return 0
        async with self._session_factory() as db:
            due = await self._wp_media_repo.list_due_dispatch(db, limit=25)
        processed = 0
        for job_id, tenant_id in due:
            if self._stopping:
                break
            if await self.process_job(tenant_id=tenant_id, job_id=job_id):
                processed += 1
        return processed

    async def reclaim_expired_leases(self) -> int:
        if self._stopping:
            return 0
        async with self._session_factory() as db:
            expired = await self._wp_media_repo.list_expired_dispatch(db, limit=25)
        reclaimed = 0
        for job_id, tenant_id in expired:
            if self._stopping:
                break
            if await self.process_job(tenant_id=tenant_id, job_id=job_id):
                reclaimed += 1
        return reclaimed

    async def reconcile_stale_dispatch(self) -> int:
        if self._stopping:
            return 0
        async with self._session_factory() as db:
            candidates = await self._wp_media_repo.list_dispatch_for_reconcile(db, limit=100)
        removed = 0
        for job_id, tenant_id in candidates:
            if self._stopping:
                break
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                if await self._wp_media_repo.delete_stale_dispatch_for_tenant(
                    db, tenant_id=tenant_id, job_id=job_id
                ):
                    removed += 1
                await db.commit()
        return removed

    def _spawn_job_task(self, *, tenant_id: str, job_id: str) -> None:
        if self._stopping:
            return
        task = asyncio.create_task(self.process_job(tenant_id=tenant_id, job_id=job_id))
        self._in_flight.add(task)
        task.add_done_callback(self._in_flight.discard)

    async def _wakeup_loop(self) -> None:
        while not self._stopping:
            try:
                async for job_id, tenant_id in self._wakeup_bus.listen_wakeups():
                    if self._stopping:
                        break
                    self._spawn_job_task(tenant_id=tenant_id, job_id=job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Media sync wakeup loop restarting: %s", exc)
                await asyncio.sleep(2.0)

    async def run_forever(
        self, *, register_signals: bool = True, drain_timeout_seconds: float = 30.0
    ) -> None:
        self._stopping = False
        self._stop_event = asyncio.Event()
        if register_signals:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                with contextlib.suppress(NotImplementedError):
                    loop.add_signal_handler(sig, self.stop)

        wakeup_task = asyncio.create_task(self._wakeup_loop())
        last_reconcile = asyncio.get_running_loop().time()
        try:
            while not self._stopping:
                await self.poll_once()
                await self.reclaim_expired_leases()
                now_mono = asyncio.get_running_loop().time()
                if now_mono - last_reconcile >= self.reconcile_interval_seconds:
                    await self.reconcile_stale_dispatch()
                    last_reconcile = now_mono
                if self._stopping:
                    break
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(), timeout=self.poll_interval_seconds
                    )
                except TimeoutError:
                    continue
        finally:
            self._stopping = True
            wakeup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await wakeup_task
            if self._in_flight:
                in_flight = list(self._in_flight)
                _, pending = await asyncio.wait(in_flight, timeout=drain_timeout_seconds)
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
            await self._wakeup_bus.aclose()

    def stop(self) -> None:
        self._stopping = True
        if self._stop_event is not None:
            self._stop_event.set()
