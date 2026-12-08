"""Service for WordPress media upload enqueueing, retry, and `requires_attention` recovery."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.media_models import WordPressMediaMapping, WordPressMediaSyncJob
from icpe.integrations.wordpress_media_adapter import WordPressMediaAdapter
from icpe.repositories.media import MediaRepository
from icpe.repositories.sites import SiteRepository
from icpe.repositories.wp_capabilities import WordPressCapabilityRepository
from icpe.repositories.wp_media import WordPressMediaRepository
from icpe.schemas.media import WordPressMediaResolveRequest
from icpe.security.network import SSRFError
from icpe.services.wp_wakeup import WordPressWakeupBus

WP_MEDIA_SYNC_WAKEUP_CHANNEL = "icpe:wp_media_sync:wakeup"


class WordPressMediaService:
    """Enforces asset readiness, capability gating, idempotency, and recovery."""

    def __init__(
        self,
        *,
        media_repo: MediaRepository,
        wp_media_repo: WordPressMediaRepository,
        site_repo: SiteRepository,
        capability_repo: WordPressCapabilityRepository,
        wakeup_bus: WordPressWakeupBus,
        adapter_factory: Callable[..., WordPressMediaAdapter] | None = None,
    ) -> None:
        self._media_repo = media_repo
        self._wp_media_repo = wp_media_repo
        self._site_repo = site_repo
        self._cap_repo = capability_repo
        self._wakeup = wakeup_bus
        self._adapter_factory = adapter_factory or self._default_adapter_factory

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

    async def enqueue_media_upload(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        asset_id: str,
        actor: str,
    ) -> WordPressMediaSyncJob:
        site = await self._site_repo.get_site(db, tenant_id, site_id)
        integration = await self._site_repo.get_integration(
            db, tenant_id=tenant_id, site_id=site.id, provider="wordpress"
        )
        if integration is None or integration.status != "connected":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="WordPress integration is not connected for this site.",
            )

        capability = await self._cap_repo.get_by_site(db, tenant_id=tenant_id, site_id=site.id)
        if capability is not None and not capability.media_upload_supported:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Target WordPress site does not support /wp/v2/media uploads.",
            )

        asset = await self._media_repo.get_asset(db, tenant_id=tenant_id, asset_id=asset_id)
        if asset.deleted_at is not None or asset.status == "deleting":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot upload a deleted or deleting media asset to WordPress.",
            )
        if asset.status != "ready":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Media asset '{asset.id}' is not ready (status='{asset.status}').",
            )

        existing_mapping = await self._wp_media_repo.get_mapping_by_asset(
            db, tenant_id=tenant_id, site_id=site.id, media_asset_id=asset.id
        )
        if existing_mapping is not None and existing_mapping.sync_status == "requires_attention":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"WordPress media mapping '{existing_mapping.id}' requires attention "
                    "and must be resolved before re-uploading."
                ),
            )

        active_job = await self._wp_media_repo.get_active_job_for_asset(
            db, tenant_id=tenant_id, site_id=site.id, media_asset_id=asset.id
        )
        if active_job is not None:
            if active_job.status == "requires_attention":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"WordPress media sync job '{active_job.id}' requires attention "
                        "and must be resolved before re-uploading."
                    ),
                )
            return active_job

        if existing_mapping is not None and existing_mapping.sync_status == "synced":
            # Already verified on WordPress; create a completed idempotent record without re-upload.
            job = WordPressMediaSyncJob(
                tenant_id=tenant_id,
                site_id=site.id,
                media_asset_id=asset.id,
                status="completed",
                fencing_token=0,
                attempt_count=0,
                max_attempts=3,
                approved_by=actor,
                approved_at=datetime.now(UTC),
                wp_media_id=existing_mapping.wp_media_id,
                completed_at=datetime.now(UTC),
            )
            db.add(job)
            await db.commit()
            await db.refresh(job)
            return job

        await self._wp_media_repo.upsert_mapping(
            db,
            tenant_id=tenant_id,
            site_id=site.id,
            media_asset_id=asset.id,
            sha256_uploaded=existing_mapping.sha256_uploaded
            if existing_mapping is not None
            else asset.sha256_original,
            sync_status="pending",
            last_error=None,
        )
        job = await self._wp_media_repo.create_job_with_dispatch(
            db,
            tenant_id=tenant_id,
            site_id=site.id,
            media_asset_id=asset.id,
            approved_by=actor,
        )
        await db.commit()
        await self._wakeup.publish_wakeup(job_id=job.id, tenant_id=tenant_id)
        return job

    async def get_job(
        self, db: AsyncSession, *, tenant_id: str, job_id: str
    ) -> WordPressMediaSyncJob:
        return await self._wp_media_repo.get_job(db, tenant_id=tenant_id, job_id=job_id)

    async def list_site_mappings(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        sync_status: str | None = None,
    ) -> list[WordPressMediaMapping]:
        await self._site_repo.get_site(db, tenant_id, site_id)
        return await self._wp_media_repo.list_mappings_for_site(
            db, tenant_id=tenant_id, site_id=site_id, sync_status=sync_status
        )

    async def retry_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
    ) -> WordPressMediaSyncJob:
        job = await self._wp_media_repo.get_job(db, tenant_id=tenant_id, job_id=job_id)
        if job.status != "failed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only 'failed' media sync jobs can be retried (current: '{job.status}').",
            )
        updated = await self._wp_media_repo.requeue_job_for_retry(db, tenant_id=tenant_id, job=job)
        await db.commit()
        await self._wakeup.publish_wakeup(job_id=updated.id, tenant_id=tenant_id)
        return updated

    async def resolve_mapping(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        mapping_id: str,
        actor: str,
        body: WordPressMediaResolveRequest,
    ) -> WordPressMediaMapping:
        mapping = await self._wp_media_repo.get_mapping_by_id(
            db, tenant_id=tenant_id, mapping_id=mapping_id
        )
        if mapping.sync_status != "requires_attention":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Only 'requires_attention' media mappings can be resolved "
                    f"(current: '{mapping.sync_status}')."
                ),
            )

        attention_job = await self._wp_media_repo.get_latest_attention_job_for_asset(
            db,
            tenant_id=tenant_id,
            site_id=mapping.site_id,
            media_asset_id=mapping.media_asset_id,
        )

        if body.action == "attach_existing":
            wp_media_id = (body.wp_media_id or "").strip()
            if not wp_media_id or not wp_media_id.isdigit():
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="wp_media_id must be a numeric WordPress media ID when attaching.",
                )
            site = await self._site_repo.get_site(db, tenant_id, mapping.site_id)
            integration = await self._site_repo.get_integration(
                db, tenant_id=tenant_id, site_id=site.id, provider="wordpress"
            )
            if integration is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="WordPress integration is not configured for this site.",
                )
            config = integration.config_json or {}
            creds = self._site_repo.decrypt_credentials(integration)
            base_url = str(config.get("base_url") or site.base_url).strip().rstrip("/")
            username = str(creds.get("username") or config.get("username") or "")
            app_password = str(creds.get("app_password") or "")
            verify_ssl = bool(config.get("verify_ssl", True))

            adapter = self._adapter_factory(
                base_url=base_url,
                username=username,
                app_password=app_password,
                verify_ssl=verify_ssl,
            )
            try:
                remote = await adapter.get_media_edit_context(wp_media_id=wp_media_id)
            except SSRFError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"WordPress media verification blocked by SSRF policy: {exc}",
                ) from exc
            except (httpx.HTTPError, ValueError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Unable to verify WordPress media {wp_media_id}: {exc}",
                ) from exc

            if remote is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"WordPress media {wp_media_id} was not found.",
                )

            source_host = (
                (urlsplit(remote.source_url).hostname or "").strip().lower().removeprefix("www.")
            )
            site_host = site.domain.strip().lower().removeprefix("www.")
            if source_host and site_host and source_host != site_host:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"WordPress media {wp_media_id} source host '{source_host}' "
                        f"does not match site domain '{site.domain}'."
                    ),
                )

            now = datetime.now(UTC)
            mapping.wp_media_id = remote.wp_media_id
            mapping.wp_source_url = remote.source_url
            mapping.wp_mime_type = remote.mime_type or mapping.wp_mime_type
            mapping.sync_status = "synced"
            mapping.last_error = None
            mapping.last_synced_at = now
            media_obj = (
                await self._wp_media_repo.finalize_media_object(
                    db,
                    tenant_id=tenant_id,
                    object_id=mapping.wp_media_object_id,
                    sync_status="synced",
                    wp_media_id=remote.wp_media_id,
                    wp_source_url=remote.source_url,
                    wp_mime_type=remote.mime_type or mapping.wp_mime_type,
                    last_error=None,
                    last_synced_at=now,
                )
                if mapping.wp_media_object_id
                else await self._wp_media_repo.get_media_object_by_sha256(
                    db,
                    tenant_id=tenant_id,
                    site_id=mapping.site_id,
                    sha256_uploaded=mapping.sha256_uploaded,
                )
            )
            if media_obj is not None:
                if mapping.wp_media_object_id is None:
                    mapping.wp_media_object_id = media_obj.id
                    await self._wp_media_repo.finalize_media_object(
                        db,
                        tenant_id=tenant_id,
                        object_id=media_obj.id,
                        sync_status="synced",
                        wp_media_id=remote.wp_media_id,
                        wp_source_url=remote.source_url,
                        wp_mime_type=remote.mime_type or mapping.wp_mime_type,
                        last_error=None,
                        last_synced_at=now,
                    )
                await self._wp_media_repo.propagate_synced_object_to_mappings(
                    db,
                    tenant_id=tenant_id,
                    object_id=media_obj.id,
                    wp_media_id=remote.wp_media_id,
                    wp_source_url=remote.source_url,
                    wp_mime_type=remote.mime_type or mapping.wp_mime_type,
                    last_synced_at=now,
                )
            if attention_job is not None:
                await self._wp_media_repo.resolve_attention_job(
                    db,
                    tenant_id=tenant_id,
                    job=attention_job,
                    new_status="completed",
                    wp_media_id=remote.wp_media_id,
                )
            await self._wp_media_repo.record_audit_event(
                db,
                tenant_id=tenant_id,
                media_asset_id=mapping.media_asset_id,
                actor=actor,
                action="wp_upload_resolved",
                details={
                    "mapping_id": mapping.id,
                    "site_id": mapping.site_id,
                    "action": body.action,
                    "wp_media_id": remote.wp_media_id,
                    "note": body.note or "",
                },
            )
        else:
            mapping.wp_media_id = None
            mapping.wp_source_url = None
            mapping.wp_mime_type = None
            mapping.sync_status = "failed"
            mapping.last_error = body.note or "Confirmed no remote WordPress media exists."
            if mapping.wp_media_object_id:
                await self._wp_media_repo.finalize_media_object(
                    db,
                    tenant_id=tenant_id,
                    object_id=mapping.wp_media_object_id,
                    sync_status="failed",
                    wp_media_id=None,
                    wp_source_url=None,
                    wp_mime_type=None,
                    last_error=mapping.last_error,
                )
            if attention_job is not None:
                await self._wp_media_repo.resolve_attention_job(
                    db,
                    tenant_id=tenant_id,
                    job=attention_job,
                    new_status="cancelled",
                    wp_media_id=None,
                    error_message=mapping.last_error,
                )
            await self._wp_media_repo.record_audit_event(
                db,
                tenant_id=tenant_id,
                media_asset_id=mapping.media_asset_id,
                actor=actor,
                action="wp_upload_resolved",
                details={
                    "mapping_id": mapping.id,
                    "site_id": mapping.site_id,
                    "action": body.action,
                    "note": body.note or "",
                },
            )

        await db.commit()
        await db.refresh(mapping)
        return mapping
