"""Tenant-scoped repository for CP-05 WordPress media mappings and upload jobs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.media_models import (
    MediaAuditEvent,
    WordPressMediaMapping,
    WordPressMediaObject,
    WordPressMediaSyncDispatch,
    WordPressMediaSyncJob,
)
from icpe.db.models import Tenant, new_id
from icpe.repositories.base import EntityNotFoundError
from icpe.security.network import redact_sensitive_dict


class WordPressMediaRepository:
    """Persistence helpers for `wordpress_media_mappings` and `wordpress_media_sync_jobs`."""

    async def get_mapping_by_id(
        self, db: AsyncSession, *, tenant_id: str, mapping_id: str
    ) -> WordPressMediaMapping:
        stmt = select(WordPressMediaMapping).where(
            WordPressMediaMapping.tenant_id == tenant_id,
            WordPressMediaMapping.id == mapping_id,
        )
        mapping = (await db.execute(stmt)).scalar_one_or_none()
        if mapping is None:
            raise EntityNotFoundError(f"WordPress media mapping '{mapping_id}' not found.")
        return mapping

    async def get_mapping_by_asset(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        media_asset_id: str,
    ) -> WordPressMediaMapping | None:
        stmt = select(WordPressMediaMapping).where(
            WordPressMediaMapping.tenant_id == tenant_id,
            WordPressMediaMapping.site_id == site_id,
            WordPressMediaMapping.media_asset_id == media_asset_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def get_mapping_by_sha256(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        sha256_uploaded: str,
    ) -> WordPressMediaMapping | None:
        stmt = select(WordPressMediaMapping).where(
            WordPressMediaMapping.tenant_id == tenant_id,
            WordPressMediaMapping.site_id == site_id,
            WordPressMediaMapping.sha256_uploaded == sha256_uploaded,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def list_mappings_for_asset(
        self, db: AsyncSession, *, tenant_id: str, media_asset_id: str
    ) -> list[WordPressMediaMapping]:
        stmt = (
            select(WordPressMediaMapping)
            .where(
                WordPressMediaMapping.tenant_id == tenant_id,
                WordPressMediaMapping.media_asset_id == media_asset_id,
            )
            .order_by(WordPressMediaMapping.created_at.desc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def list_mappings_for_site(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        sync_status: str | None = None,
    ) -> list[WordPressMediaMapping]:
        filters = [
            WordPressMediaMapping.tenant_id == tenant_id,
            WordPressMediaMapping.site_id == site_id,
        ]
        if sync_status:
            filters.append(WordPressMediaMapping.sync_status == sync_status)
        stmt = (
            select(WordPressMediaMapping)
            .where(*filters)
            .order_by(WordPressMediaMapping.updated_at.desc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def list_mappings_for_assets_on_site(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        media_asset_ids: list[str],
    ) -> dict[str, WordPressMediaMapping]:
        if not media_asset_ids:
            return {}
        stmt = select(WordPressMediaMapping).where(
            WordPressMediaMapping.tenant_id == tenant_id,
            WordPressMediaMapping.site_id == site_id,
            WordPressMediaMapping.media_asset_id.in_(media_asset_ids),
        )
        rows = (await db.execute(stmt)).scalars().all()
        return {row.media_asset_id: row for row in rows}

    async def get_media_object_by_sha256(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        sha256_uploaded: str,
    ) -> WordPressMediaObject | None:
        stmt = select(WordPressMediaObject).where(
            WordPressMediaObject.tenant_id == tenant_id,
            WordPressMediaObject.site_id == site_id,
            WordPressMediaObject.sha256_uploaded == sha256_uploaded,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def acquire_or_get_media_object(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        sha256_uploaded: str,
        job_id: str,
        fencing_token: int,
    ) -> tuple[WordPressMediaObject, str]:
        """Atomically get or claim canonical `(tenant_id, site_id, sha256_uploaded)` upload slot.

        Returns `(obj, state)` where `state` is one of:
        - `"synced"`: already verified on WordPress (`wp_media_id` and `wp_source_url` present)
        - `"requires_attention"`: ambiguous prior outcome awaiting manual resolution
        - `"in_flight"`: another active job currently holds the upload slot
        - `"stale"`: a newer attempt of this job already owns a higher fencing token
        - `"claimed"`: this job now owns `sync_status="uploading"` and may execute HTTP upload
        """
        now = datetime.now(UTC)
        dialect = db.bind.dialect.name if db.bind is not None else ""
        if dialect == "postgresql":
            stmt = (
                pg_insert(WordPressMediaObject)
                .values(
                    id=new_id("wmo"),
                    tenant_id=tenant_id,
                    site_id=site_id,
                    sha256_uploaded=sha256_uploaded,
                    sync_status="pending",
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(
                    constraint="uq_wp_media_objects_tenant_site_sha256",
                )
            )
            await db.execute(stmt)
        else:
            existing = await self.get_media_object_by_sha256(
                db, tenant_id=tenant_id, site_id=site_id, sha256_uploaded=sha256_uploaded
            )
            if existing is None:
                db.add(
                    WordPressMediaObject(
                        tenant_id=tenant_id,
                        site_id=site_id,
                        sha256_uploaded=sha256_uploaded,
                        sync_status="pending",
                    )
                )
                await db.flush()

        lock_stmt = select(WordPressMediaObject).where(
            WordPressMediaObject.tenant_id == tenant_id,
            WordPressMediaObject.site_id == site_id,
            WordPressMediaObject.sha256_uploaded == sha256_uploaded,
        )
        if dialect == "postgresql":
            lock_stmt = lock_stmt.with_for_update()
        obj = (await db.execute(lock_stmt)).scalar_one()

        if obj.sync_status == "synced" and obj.wp_media_id and obj.wp_source_url:
            return obj, "synced"
        if obj.sync_status == "requires_attention":
            return obj, "requires_attention"
        if obj.sync_status == "uploading":
            if obj.claiming_job_id == job_id and obj.claiming_fencing_token == fencing_token:
                return obj, "claimed"
            if (
                obj.claiming_job_id == job_id
                and obj.claiming_fencing_token is not None
                and obj.claiming_fencing_token > fencing_token
            ):
                # A newer reclaimed attempt already holds a higher fencing token.
                return obj, "stale"
            if obj.claiming_job_id == job_id and (
                obj.claiming_fencing_token is None or obj.claiming_fencing_token < fencing_token
            ):
                # Same job reclaimed after lease expiry while an earlier attempt was uploading:
                # fail closed into `requires_attention` to prevent duplicate remote uploads.
                obj.sync_status = "requires_attention"
                obj.claiming_job_id = None
                obj.claiming_fencing_token = None
                obj.last_error = (
                    "Previous upload attempt lease expired with unknown remote outcome."
                )
                await db.flush()
                return obj, "requires_attention"
            if obj.claiming_job_id and obj.claiming_job_id != job_id:
                return obj, "in_flight"

        obj.sync_status = "uploading"
        obj.claiming_job_id = job_id
        obj.claiming_fencing_token = fencing_token
        obj.last_error = None
        await db.flush()
        return obj, "claimed"

    async def finalize_media_object(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        object_id: str,
        sync_status: str,
        wp_media_id: str | None = None,
        wp_source_url: str | None = None,
        wp_mime_type: str | None = None,
        last_error: str | None = None,
        last_synced_at: datetime | None = None,
        clear_claim: bool = True,
        expected_job_id: str | None = None,
        expected_fencing_token: int | None = None,
    ) -> WordPressMediaObject | None:
        now = datetime.now(UTC)
        filters = [
            WordPressMediaObject.tenant_id == tenant_id,
            WordPressMediaObject.id == object_id,
        ]
        if expected_job_id is not None:
            filters.append(WordPressMediaObject.claiming_job_id == expected_job_id)
            filters.append(WordPressMediaObject.claiming_fencing_token == expected_fencing_token)

        values: dict[str, Any] = {
            "sync_status": sync_status,
            "last_error": last_error,
            "updated_at": now,
        }
        if wp_media_id is not None or sync_status in ("pending", "failed"):
            values["wp_media_id"] = wp_media_id
        if wp_source_url is not None or sync_status in ("pending", "failed"):
            values["wp_source_url"] = wp_source_url
        if wp_mime_type is not None or sync_status in ("pending", "failed"):
            values["wp_mime_type"] = wp_mime_type
        if last_synced_at is not None:
            values["last_synced_at"] = last_synced_at
        if clear_claim:
            values["claiming_job_id"] = None
            values["claiming_fencing_token"] = None

        stmt = (
            update(WordPressMediaObject)
            .where(*filters)
            .values(**values)
            .returning(WordPressMediaObject)
        )
        obj = (await db.execute(stmt)).scalar_one_or_none()
        await db.flush()
        return obj

    async def propagate_synced_object_to_mappings(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        object_id: str,
        wp_media_id: str,
        wp_source_url: str,
        wp_mime_type: str | None,
        last_synced_at: datetime,
    ) -> None:
        await db.execute(
            update(WordPressMediaMapping)
            .where(
                WordPressMediaMapping.tenant_id == tenant_id,
                WordPressMediaMapping.wp_media_object_id == object_id,
                WordPressMediaMapping.sync_status.in_(
                    ("pending", "uploading", "requires_attention")
                ),
            )
            .values(
                wp_media_id=wp_media_id,
                wp_source_url=wp_source_url,
                wp_mime_type=wp_mime_type,
                sync_status="synced",
                last_error=None,
                last_synced_at=last_synced_at,
            )
        )
        await db.flush()

    async def upsert_mapping(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        media_asset_id: str,
        sha256_uploaded: str,
        sync_status: str,
        wp_media_object_id: str | None = None,
        wp_media_id: str | None = None,
        wp_source_url: str | None = None,
        wp_mime_type: str | None = None,
        last_error: str | None = None,
        last_synced_at: datetime | None = None,
    ) -> WordPressMediaMapping:
        existing = await self.get_mapping_by_asset(
            db, tenant_id=tenant_id, site_id=site_id, media_asset_id=media_asset_id
        )

        if existing is None:
            mapping = WordPressMediaMapping(
                tenant_id=tenant_id,
                site_id=site_id,
                media_asset_id=media_asset_id,
                wp_media_object_id=wp_media_object_id,
                sha256_uploaded=sha256_uploaded,
                wp_media_id=wp_media_id,
                wp_source_url=wp_source_url,
                wp_mime_type=wp_mime_type,
                sync_status=sync_status,
                last_error=last_error,
                last_synced_at=last_synced_at,
            )
            db.add(mapping)
            await db.flush()
            return mapping

        if wp_media_object_id is not None:
            existing.wp_media_object_id = wp_media_object_id
        existing.sha256_uploaded = sha256_uploaded
        existing.sync_status = sync_status
        if wp_media_id is not None or sync_status in ("pending", "failed"):
            existing.wp_media_id = wp_media_id
        if wp_source_url is not None or sync_status in ("pending", "failed"):
            existing.wp_source_url = wp_source_url
        if wp_mime_type is not None or sync_status in ("pending", "failed"):
            existing.wp_mime_type = wp_mime_type
        existing.last_error = last_error
        if last_synced_at is not None:
            existing.last_synced_at = last_synced_at
        await db.flush()
        return existing

    async def get_job(
        self, db: AsyncSession, *, tenant_id: str, job_id: str
    ) -> WordPressMediaSyncJob:
        stmt = select(WordPressMediaSyncJob).where(
            WordPressMediaSyncJob.tenant_id == tenant_id,
            WordPressMediaSyncJob.id == job_id,
        )
        job = (await db.execute(stmt)).scalar_one_or_none()
        if job is None:
            raise EntityNotFoundError(f"WordPress media sync job '{job_id}' not found.")
        return job

    async def get_active_job_for_asset(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        media_asset_id: str,
    ) -> WordPressMediaSyncJob | None:
        stmt = (
            select(WordPressMediaSyncJob)
            .where(
                WordPressMediaSyncJob.tenant_id == tenant_id,
                WordPressMediaSyncJob.site_id == site_id,
                WordPressMediaSyncJob.media_asset_id == media_asset_id,
                WordPressMediaSyncJob.status.in_(("queued", "running", "requires_attention")),
            )
            .order_by(WordPressMediaSyncJob.created_at.desc())
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def get_latest_attention_job_for_asset(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        media_asset_id: str,
    ) -> WordPressMediaSyncJob | None:
        stmt = (
            select(WordPressMediaSyncJob)
            .where(
                WordPressMediaSyncJob.tenant_id == tenant_id,
                WordPressMediaSyncJob.site_id == site_id,
                WordPressMediaSyncJob.media_asset_id == media_asset_id,
                WordPressMediaSyncJob.status == "requires_attention",
            )
            .order_by(WordPressMediaSyncJob.created_at.desc())
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def create_job_with_dispatch(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        media_asset_id: str,
        approved_by: str,
    ) -> WordPressMediaSyncJob:
        now = datetime.now(UTC)
        job = WordPressMediaSyncJob(
            tenant_id=tenant_id,
            site_id=site_id,
            media_asset_id=media_asset_id,
            status="queued",
            fencing_token=0,
            attempt_count=0,
            max_attempts=3,
            approved_by=approved_by,
            approved_at=now,
        )
        db.add(job)
        await db.flush()

        db.add(
            WordPressMediaSyncDispatch(
                job_id=job.id,
                tenant_id=tenant_id,
                status="queued",
                available_at=now,
            )
        )
        await db.flush()
        return job

    async def _upsert_dispatch(
        self,
        db: AsyncSession,
        *,
        job_id: str,
        tenant_id: str,
        status_value: str,
        available_at: datetime,
        lease_expires_at: datetime | None = None,
    ) -> None:
        dialect = db.bind.dialect.name if db.bind is not None else ""
        if dialect == "postgresql":
            stmt = (
                pg_insert(WordPressMediaSyncDispatch)
                .values(
                    job_id=job_id,
                    tenant_id=tenant_id,
                    status=status_value,
                    available_at=available_at,
                    lease_expires_at=lease_expires_at,
                )
                .on_conflict_do_update(
                    index_elements=[WordPressMediaSyncDispatch.job_id],
                    set_={
                        "status": status_value,
                        "available_at": available_at,
                        "lease_expires_at": lease_expires_at,
                    },
                )
            )
            await db.execute(stmt)
            return

        existing = (
            await db.execute(
                select(WordPressMediaSyncDispatch).where(
                    WordPressMediaSyncDispatch.job_id == job_id
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                WordPressMediaSyncDispatch(
                    job_id=job_id,
                    tenant_id=tenant_id,
                    status=status_value,
                    available_at=available_at,
                    lease_expires_at=lease_expires_at,
                )
            )
        else:
            existing.status = status_value
            existing.available_at = available_at
            existing.lease_expires_at = lease_expires_at
        await db.flush()

    async def requeue_job_for_retry(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job: WordPressMediaSyncJob,
    ) -> WordPressMediaSyncJob:
        now = datetime.now(UTC)
        job.status = "queued"
        job.next_retry_at = now
        job.lease_expires_at = None
        job.worker_id = None
        job.error_code = None
        job.error_message = None
        job.completed_at = None
        await db.flush()
        await self._upsert_dispatch(
            db,
            job_id=job.id,
            tenant_id=tenant_id,
            status_value="queued",
            available_at=now,
            lease_expires_at=None,
        )
        return job

    async def claim_job_for_tenant(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        worker_id: str,
        lease_seconds: int = 120,
        now: datetime | None = None,
    ) -> WordPressMediaSyncJob | None:
        ts = now or datetime.now(UTC)
        tenant_row = (
            await db.execute(select(Tenant.id).where(Tenant.id == tenant_id))
        ).scalar_one_or_none()
        if tenant_row is None:
            return None

        stmt = (
            select(WordPressMediaSyncJob)
            .where(
                WordPressMediaSyncJob.id == job_id,
                WordPressMediaSyncJob.tenant_id == tenant_id,
                or_(
                    and_(
                        WordPressMediaSyncJob.status == "queued",
                        or_(
                            WordPressMediaSyncJob.next_retry_at.is_(None),
                            WordPressMediaSyncJob.next_retry_at <= ts,
                        ),
                    ),
                    and_(
                        WordPressMediaSyncJob.status == "running",
                        WordPressMediaSyncJob.lease_expires_at.is_not(None),
                        WordPressMediaSyncJob.lease_expires_at < ts,
                    ),
                ),
            )
            .with_for_update(skip_locked=True)
        )
        job = (await db.execute(stmt)).scalar_one_or_none()
        if job is None:
            return None

        lease_until = ts + timedelta(seconds=lease_seconds)
        job.status = "running"
        job.worker_id = worker_id
        job.fencing_token = int(job.fencing_token) + 1
        job.lease_expires_at = lease_until
        job.attempt_count = int(job.attempt_count) + 1
        if job.started_at is None:
            job.started_at = ts

        await db.execute(
            update(WordPressMediaSyncDispatch)
            .where(
                WordPressMediaSyncDispatch.job_id == job.id,
                WordPressMediaSyncDispatch.tenant_id == tenant_id,
            )
            .values(status="running", lease_expires_at=lease_until)
        )
        await db.flush()
        return job

    async def renew_lease(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        worker_id: str,
        fencing_token: int,
        lease_seconds: int = 120,
        now: datetime | None = None,
    ) -> bool:
        ts = now or datetime.now(UTC)
        lease_until = ts + timedelta(seconds=lease_seconds)
        res = await db.execute(
            update(WordPressMediaSyncJob)
            .where(
                WordPressMediaSyncJob.id == job_id,
                WordPressMediaSyncJob.tenant_id == tenant_id,
                WordPressMediaSyncJob.status == "running",
                WordPressMediaSyncJob.worker_id == worker_id,
                WordPressMediaSyncJob.fencing_token == fencing_token,
            )
            .values(lease_expires_at=lease_until, updated_at=ts)
        )
        if int(getattr(res, "rowcount", 0) or 0) == 0:
            return False
        await db.execute(
            update(WordPressMediaSyncDispatch)
            .where(
                WordPressMediaSyncDispatch.job_id == job_id,
                WordPressMediaSyncDispatch.tenant_id == tenant_id,
            )
            .values(lease_expires_at=lease_until)
        )
        await db.flush()
        return True

    async def transition_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        fencing_token: int,
        new_status: str,
        dispatch_status: str,
        wp_media_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        next_retry_at: datetime | None = None,
        completed_at: datetime | None = None,
    ) -> bool:
        ts = datetime.now(UTC)
        values: dict[str, Any] = {
            "status": new_status,
            "error_code": error_code,
            "error_message": error_message,
            "next_retry_at": next_retry_at,
            "updated_at": ts,
        }
        if wp_media_id is not None:
            values["wp_media_id"] = wp_media_id
        if new_status != "running":
            values["lease_expires_at"] = None
        if completed_at is not None:
            values["completed_at"] = completed_at

        res = await db.execute(
            update(WordPressMediaSyncJob)
            .where(
                WordPressMediaSyncJob.id == job_id,
                WordPressMediaSyncJob.tenant_id == tenant_id,
                WordPressMediaSyncJob.fencing_token == fencing_token,
            )
            .values(**values)
        )
        if int(getattr(res, "rowcount", 0) or 0) == 0:
            return False

        await self._upsert_dispatch(
            db,
            job_id=job_id,
            tenant_id=tenant_id,
            status_value=dispatch_status,
            available_at=next_retry_at or ts,
            lease_expires_at=None,
        )
        await db.flush()
        return True

    async def list_due_dispatch(
        self, db: AsyncSession, *, limit: int = 25, now: datetime | None = None
    ) -> list[tuple[str, str]]:
        ts = now or datetime.now(UTC)
        stmt = (
            select(WordPressMediaSyncDispatch.job_id, WordPressMediaSyncDispatch.tenant_id)
            .where(
                WordPressMediaSyncDispatch.status == "queued",
                WordPressMediaSyncDispatch.available_at <= ts,
            )
            .order_by(WordPressMediaSyncDispatch.available_at.asc())
            .limit(limit)
        )
        rows = (await db.execute(stmt)).all()
        return [(str(r[0]), str(r[1])) for r in rows]

    async def list_expired_dispatch(
        self, db: AsyncSession, *, limit: int = 25, now: datetime | None = None
    ) -> list[tuple[str, str]]:
        ts = now or datetime.now(UTC)
        stmt = (
            select(WordPressMediaSyncDispatch.job_id, WordPressMediaSyncDispatch.tenant_id)
            .where(
                WordPressMediaSyncDispatch.status == "running",
                WordPressMediaSyncDispatch.lease_expires_at.is_not(None),
                WordPressMediaSyncDispatch.lease_expires_at < ts,
            )
            .order_by(WordPressMediaSyncDispatch.lease_expires_at.asc())
            .limit(limit)
        )
        rows = (await db.execute(stmt)).all()
        return [(str(r[0]), str(r[1])) for r in rows]

    async def list_dispatch_for_reconcile(
        self, db: AsyncSession, *, limit: int = 100
    ) -> list[tuple[str, str]]:
        stmt = (
            select(WordPressMediaSyncDispatch.job_id, WordPressMediaSyncDispatch.tenant_id)
            .where(WordPressMediaSyncDispatch.status.in_(("queued", "running", "done")))
            .limit(limit)
        )
        rows = (await db.execute(stmt)).all()
        return [(str(r[0]), str(r[1])) for r in rows]

    async def delete_stale_dispatch_for_tenant(
        self, db: AsyncSession, *, tenant_id: str, job_id: str
    ) -> bool:
        job = (
            await db.execute(
                select(WordPressMediaSyncJob.status).where(
                    WordPressMediaSyncJob.id == job_id,
                    WordPressMediaSyncJob.tenant_id == tenant_id,
                )
            )
        ).scalar_one_or_none()
        if job is None or job in ("completed", "failed", "cancelled", "requires_attention"):
            await db.execute(
                delete(WordPressMediaSyncDispatch).where(
                    WordPressMediaSyncDispatch.job_id == job_id,
                    WordPressMediaSyncDispatch.tenant_id == tenant_id,
                )
            )
            await db.flush()
            return True
        return False

    async def resolve_attention_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job: WordPressMediaSyncJob,
        new_status: str,
        wp_media_id: str | None,
        error_message: str | None = None,
    ) -> WordPressMediaSyncJob:
        now = datetime.now(UTC)
        job.status = new_status
        job.wp_media_id = wp_media_id
        job.error_code = None if new_status == "completed" else "resolved_no_remote_media"
        job.error_message = error_message
        job.completed_at = now
        job.lease_expires_at = None
        await db.execute(
            delete(WordPressMediaSyncDispatch).where(
                WordPressMediaSyncDispatch.job_id == job.id,
                WordPressMediaSyncDispatch.tenant_id == tenant_id,
            )
        )
        await db.flush()
        return job

    async def record_audit_event(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        media_asset_id: str,
        actor: str,
        action: str,
        details: dict[str, Any] | None = None,
    ) -> MediaAuditEvent:
        event = MediaAuditEvent(
            tenant_id=tenant_id,
            media_asset_id=media_asset_id,
            actor=actor,
            action=action,
            details_json=redact_sensitive_dict(details or {}),
        )
        db.add(event)
        await db.flush()
        return event
