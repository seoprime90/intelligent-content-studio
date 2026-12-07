"""Tenant-scoped repository for CP-05 Media Library, processing jobs, and audit events."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import delete, exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from icpe.db.media_models import (
    MediaAsset,
    MediaAssetUsage,
    MediaAuditEvent,
    MediaProcessingDispatch,
    MediaProcessingJob,
    WordPressMediaSyncJob,
)
from icpe.db.models import Article, ContentProject, new_id
from icpe.repositories.base import ValidationConflictError


def extract_media_asset_usages(blocks_json: list[Any]) -> list[tuple[int, str]]:
    """Extract `(block_index, media_asset_id)` references from `core/image` blocks."""
    refs: list[tuple[int, str]] = []
    for idx, block in enumerate(blocks_json):
        if not isinstance(block, dict):
            continue
        if str(block.get("type") or "").strip() != "core/image":
            continue
        raw_id = block.get("media_asset_id")
        if isinstance(raw_id, str) and raw_id.strip():
            refs.append((idx, raw_id.strip()))
    return refs


class MediaRepository:
    """Persistence helpers for `media_assets`, `media_processing_jobs`, and audit events."""

    async def get_active_by_sha256(
        self, db: AsyncSession, *, tenant_id: str, sha256_original: str
    ) -> MediaAsset | None:
        stmt = select(MediaAsset).where(
            MediaAsset.tenant_id == tenant_id,
            MediaAsset.sha256_original == sha256_original,
            MediaAsset.deleted_at.is_(None),
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def get_assets_by_ids(
        self, db: AsyncSession, *, tenant_id: str, asset_ids: list[str]
    ) -> dict[str, MediaAsset]:
        if not asset_ids:
            return {}
        stmt = select(MediaAsset).where(
            MediaAsset.tenant_id == tenant_id,
            MediaAsset.id.in_(asset_ids),
        )
        rows = (await db.execute(stmt)).scalars().all()
        return {row.id: row for row in rows}

    async def acquire_tenant_quota_lock(self, db: AsyncSession, *, tenant_id: str) -> None:
        """Acquire a transaction-scoped advisory lock keyed by 32-bit tenant hash.

        Rare 32-bit `hashtext` collisions can serialize unrelated tenants without
        affecting tenant isolation (enforced by FORCE RLS) or quota correctness.
        """
        dialect = db.bind.dialect.name if db.bind is not None else ""
        if dialect == "postgresql":
            await db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('media_quota'), hashtext(:tid))"),
                {"tid": tenant_id},
            )

    async def get_tenant_usage_totals(self, db: AsyncSession, *, tenant_id: str) -> tuple[int, int]:
        stmt = select(
            func.coalesce(func.sum(MediaAsset.byte_size + MediaAsset.derived_byte_size), 0),
            func.count(MediaAsset.id),
        ).where(
            MediaAsset.tenant_id == tenant_id,
            MediaAsset.deleted_at.is_(None),
        )
        row = (await db.execute(stmt)).one()
        return int(row[0] or 0), int(row[1] or 0)

    async def create_asset_idempotent(
        self,
        db: AsyncSession,
        *,
        asset_id: str,
        tenant_id: str,
        site_id: str | None,
        sha256_original: str,
        original_filename: str,
        mime_type: str,
        byte_size: int,
        width: int,
        height: int,
        storage_bucket: str,
        original_object_key: str,
        title: str,
        alt_text: str,
        caption: str,
        category: str,
        tags: list[str],
    ) -> tuple[MediaAsset, bool]:
        now = datetime.now(UTC)
        dialect = db.bind.dialect.name if db.bind is not None else ""
        if dialect == "postgresql":
            stmt = (
                pg_insert(MediaAsset)
                .values(
                    id=asset_id,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    sha256_original=sha256_original,
                    original_filename=original_filename,
                    mime_type=mime_type,
                    byte_size=byte_size,
                    derived_byte_size=0,
                    width=width,
                    height=height,
                    storage_bucket=storage_bucket,
                    original_object_key=original_object_key,
                    variants_json={},
                    title=title,
                    alt_text=alt_text,
                    caption=caption,
                    category=category,
                    tags_json=tags,
                    status="processing",
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=[MediaAsset.tenant_id, MediaAsset.sha256_original],
                    index_where=MediaAsset.deleted_at.is_(None),
                )
            )
            res = await db.execute(stmt)
            inserted = int(getattr(res, "rowcount", 0) or 0) > 0
            existing = await self.get_active_by_sha256(
                db, tenant_id=tenant_id, sha256_original=sha256_original
            )
            if existing is None:
                raise RuntimeError("Canonical media asset missing after idempotent insert.")
            return existing, inserted

        existing = await self.get_active_by_sha256(
            db, tenant_id=tenant_id, sha256_original=sha256_original
        )
        if existing is not None:
            return existing, False

        asset = MediaAsset(
            id=asset_id,
            tenant_id=tenant_id,
            site_id=site_id,
            sha256_original=sha256_original,
            original_filename=original_filename,
            mime_type=mime_type,
            byte_size=byte_size,
            derived_byte_size=0,
            width=width,
            height=height,
            storage_bucket=storage_bucket,
            original_object_key=original_object_key,
            variants_json={},
            title=title,
            alt_text=alt_text,
            caption=caption,
            category=category,
            tags_json=tags,
            status="processing",
        )
        db.add(asset)
        await db.flush()
        return asset, True

    async def create_processing_job_with_dispatch(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        media_asset_id: str,
    ) -> MediaProcessingJob:
        now = datetime.now(UTC)
        job = MediaProcessingJob(
            id=new_id("mpj"),
            tenant_id=tenant_id,
            media_asset_id=media_asset_id,
            status="queued",
        )
        db.add(job)
        await db.flush()
        db.add(
            MediaProcessingDispatch(
                job_id=job.id,
                tenant_id=tenant_id,
                status="queued",
                available_at=now,
                lease_expires_at=None,
            )
        )
        await db.flush()
        return job

    async def list_due_dispatch(
        self, db: AsyncSession, *, limit: int = 20, now: datetime | None = None
    ) -> list[tuple[str, str]]:
        ts = now or datetime.now(UTC)
        stmt = (
            select(MediaProcessingDispatch.job_id, MediaProcessingDispatch.tenant_id)
            .where(
                or_(
                    (
                        (MediaProcessingDispatch.status == "queued")
                        & (MediaProcessingDispatch.available_at <= ts)
                    ),
                    (
                        (MediaProcessingDispatch.status == "running")
                        & (MediaProcessingDispatch.lease_expires_at.is_not(None))
                        & (MediaProcessingDispatch.lease_expires_at < ts)
                    ),
                )
            )
            .order_by(MediaProcessingDispatch.available_at.asc())
            .limit(limit)
        )
        return [(row[0], row[1]) for row in (await db.execute(stmt)).all()]

    async def claim_processing_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        worker_id: str,
        lease_seconds: int = 120,
        now: datetime | None = None,
    ) -> MediaProcessingJob | None:
        ts = now or datetime.now(UTC)
        lease_until = ts + timedelta(seconds=lease_seconds)

        # Canonical lock order: MediaAsset -> MediaProcessingJob -> MediaProcessingDispatch.
        # Look up media_asset_id unlocked first, then lock MediaAsset BEFORE MediaProcessingJob
        # so worker reclamation cannot deadlock with MediaRetentionSweeper.
        asset_id = (
            await db.execute(
                select(MediaProcessingJob.media_asset_id).where(
                    MediaProcessingJob.id == job_id,
                    MediaProcessingJob.tenant_id == tenant_id,
                )
            )
        ).scalar_one_or_none()
        if asset_id is None:
            return None

        asset = (
            await db.execute(
                select(MediaAsset)
                .where(
                    MediaAsset.id == asset_id,
                    MediaAsset.tenant_id == tenant_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if asset is None or asset.status == "deleting":
            return None

        stmt = (
            select(MediaProcessingJob)
            .where(
                MediaProcessingJob.id == job_id,
                MediaProcessingJob.tenant_id == tenant_id,
                or_(
                    (
                        (MediaProcessingJob.status == "queued")
                        & (
                            MediaProcessingJob.next_retry_at.is_(None)
                            | (MediaProcessingJob.next_retry_at <= ts)
                        )
                    ),
                    (
                        (MediaProcessingJob.status == "running")
                        & (MediaProcessingJob.lease_expires_at.is_not(None))
                        & (MediaProcessingJob.lease_expires_at < ts)
                    ),
                ),
            )
            .with_for_update(skip_locked=True)
        )
        job = (await db.execute(stmt)).scalar_one_or_none()
        if job is None:
            return None

        job.status = "running"
        job.worker_id = worker_id
        job.fencing_token = int(job.fencing_token) + 1
        job.lease_expires_at = lease_until
        job.attempt_count = int(job.attempt_count) + 1
        job.started_at = job.started_at or ts
        job.updated_at = ts

        await db.execute(
            update(MediaProcessingDispatch)
            .where(MediaProcessingDispatch.job_id == job.id)
            .values(status="running", available_at=ts, lease_expires_at=lease_until)
        )
        await db.flush()
        return job

    async def get_job_and_asset_for_processing(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        media_asset_id: str,
    ) -> tuple[MediaProcessingJob | None, MediaAsset | None]:
        # Canonical lock order: MediaAsset -> MediaProcessingJob.
        asset_stmt = (
            select(MediaAsset)
            .where(
                MediaAsset.id == media_asset_id,
                MediaAsset.tenant_id == tenant_id,
            )
            .with_for_update()
        )
        job_stmt = (
            select(MediaProcessingJob)
            .where(
                MediaProcessingJob.id == job_id,
                MediaProcessingJob.tenant_id == tenant_id,
            )
            .with_for_update()
        )
        asset = (await db.execute(asset_stmt)).scalar_one_or_none()
        job = (await db.execute(job_stmt)).scalar_one_or_none()
        return job, asset

    async def complete_processing_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        media_asset_id: str,
        fencing_token: int,
        variants_json: dict[str, Any],
        derived_byte_size: int,
        width: int,
        height: int,
    ) -> bool:
        ts = datetime.now(UTC)
        res = await db.execute(
            update(MediaProcessingJob)
            .where(
                MediaProcessingJob.id == job_id,
                MediaProcessingJob.tenant_id == tenant_id,
                MediaProcessingJob.status == "running",
                MediaProcessingJob.fencing_token == fencing_token,
            )
            .values(
                status="completed",
                lease_expires_at=None,
                completed_at=ts,
                updated_at=ts,
            )
        )
        if int(getattr(res, "rowcount", 0) or 0) == 0:
            return False

        asset_res = await db.execute(
            update(MediaAsset)
            .where(
                MediaAsset.id == media_asset_id,
                MediaAsset.tenant_id == tenant_id,
                MediaAsset.deleted_at.is_(None),
                MediaAsset.status != "deleting",
            )
            .values(
                status="ready",
                width=width,
                height=height,
                variants_json=variants_json,
                derived_byte_size=derived_byte_size,
                error_code=None,
                error_message=None,
                updated_at=ts,
            )
        )
        if int(getattr(asset_res, "rowcount", 0) or 0) == 0:
            return False
        await db.execute(
            update(MediaProcessingDispatch)
            .where(MediaProcessingDispatch.job_id == job_id)
            .values(status="done", lease_expires_at=None)
        )
        return True

    async def fail_processing_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        media_asset_id: str,
        fencing_token: int,
        attempt_count: int,
        max_attempts: int,
        error_code: str,
        error_message: str,
        retryable: bool,
    ) -> bool:
        ts = datetime.now(UTC)
        should_retry = retryable and attempt_count < max_attempts
        new_status = "queued" if should_retry else "failed"
        next_retry = ts + timedelta(seconds=15 * attempt_count) if should_retry else None
        dispatch_status = "queued" if should_retry else "done"

        res = await db.execute(
            update(MediaProcessingJob)
            .where(
                MediaProcessingJob.id == job_id,
                MediaProcessingJob.tenant_id == tenant_id,
                MediaProcessingJob.status == "running",
                MediaProcessingJob.fencing_token == fencing_token,
            )
            .values(
                status=new_status,
                lease_expires_at=None,
                next_retry_at=next_retry,
                error_code=error_code,
                error_message=error_message,
                completed_at=None if should_retry else ts,
                updated_at=ts,
            )
        )
        if int(getattr(res, "rowcount", 0) or 0) == 0:
            return False

        if not should_retry:
            await db.execute(
                update(MediaAsset)
                .where(
                    MediaAsset.id == media_asset_id,
                    MediaAsset.tenant_id == tenant_id,
                    MediaAsset.deleted_at.is_(None),
                    MediaAsset.status != "deleting",
                )
                .values(
                    status="failed",
                    error_code=error_code,
                    error_message=error_message,
                    updated_at=ts,
                )
            )
        await db.execute(
            update(MediaProcessingDispatch)
            .where(MediaProcessingDispatch.job_id == job_id)
            .values(
                status=dispatch_status,
                available_at=next_retry or ts,
                lease_expires_at=None,
            )
        )
        return True

    async def get_asset(
        self, db: AsyncSession, *, tenant_id: str, asset_id: str, for_update: bool = False
    ) -> MediaAsset:
        stmt = select(MediaAsset).where(
            MediaAsset.id == asset_id,
            MediaAsset.tenant_id == tenant_id,
            MediaAsset.deleted_at.is_(None),
        )
        if for_update:
            stmt = stmt.with_for_update()
        asset = (await db.execute(stmt)).scalar_one_or_none()
        if asset is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Media asset not found."
            )
        return asset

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
    ) -> tuple[list[MediaAsset], int]:
        filters = [MediaAsset.tenant_id == tenant_id, MediaAsset.deleted_at.is_(None)]
        if site_id:
            filters.append(MediaAsset.site_id == site_id)
        if category:
            filters.append(MediaAsset.category == category)
        if status_filter:
            filters.append(MediaAsset.status == status_filter)
        if query_text and query_text.strip():
            like = f"%{query_text.strip()}%"
            filters.append(
                or_(
                    MediaAsset.title.ilike(like),
                    MediaAsset.alt_text.ilike(like),
                    MediaAsset.caption.ilike(like),
                    MediaAsset.original_filename.ilike(like),
                )
            )

        total = int(
            (await db.execute(select(func.count(MediaAsset.id)).where(*filters))).scalar_one()
        )
        rows = list(
            (
                await db.execute(
                    select(MediaAsset)
                    .where(*filters)
                    .order_by(MediaAsset.created_at.desc())
                    .limit(limit)
                    .offset(offset)
                )
            )
            .scalars()
            .all()
        )
        return rows, total

    async def count_all_usages(self, db: AsyncSession, *, tenant_id: str, asset_id: str) -> int:
        """Count all `media_asset_usages` rows (active, approved, and historical)."""
        stmt = select(func.count(MediaAssetUsage.id)).where(
            MediaAssetUsage.tenant_id == tenant_id,
            MediaAssetUsage.media_asset_id == asset_id,
        )
        return int((await db.execute(stmt)).scalar_one() or 0)

    async def count_active_usages(self, db: AsyncSession, *, tenant_id: str, asset_id: str) -> int:
        return await self.count_all_usages(db, tenant_id=tenant_id, asset_id=asset_id)

    async def count_protected_usages(
        self, db: AsyncSession, *, tenant_id: str, asset_id: str
    ) -> int:
        """Count usages on active (latest draft, pending_approval) or approved article revisions."""
        art_alias = aliased(Article, name="a_latest")
        latest_version_sq = (
            select(func.max(art_alias.version))
            .where(
                art_alias.tenant_id == tenant_id,
                art_alias.project_id == Article.project_id,
            )
            .correlate(Article)
            .scalar_subquery()
        )
        stmt = (
            select(func.count(MediaAssetUsage.id))
            .select_from(MediaAssetUsage)
            .join(
                Article,
                (Article.id == MediaAssetUsage.article_id)
                & (Article.project_id == MediaAssetUsage.project_id)
                & (Article.tenant_id == MediaAssetUsage.tenant_id),
            )
            .join(
                ContentProject,
                (ContentProject.id == Article.project_id)
                & (ContentProject.tenant_id == Article.tenant_id),
            )
            .where(
                MediaAssetUsage.tenant_id == tenant_id,
                MediaAssetUsage.media_asset_id == asset_id,
                or_(
                    Article.status == "approved",
                    Article.ready_for_handoff.is_(True),
                    ContentProject.approved_article_id == Article.id,
                    Article.status == "pending_approval",
                    (Article.status == "draft") & (Article.version == latest_version_sq),
                ),
            )
        )
        return int((await db.execute(stmt)).scalar_one() or 0)

    async def sync_article_usages(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        article_version: int,
        blocks_json: list[Any],
    ) -> int:
        """Idempotently record `media_asset_usages` for an immutable article revision."""
        refs = extract_media_asset_usages(blocks_json)
        if not refs:
            return 0

        distinct_ids = sorted({mid for _, mid in refs})
        dialect = db.bind.dialect.name if db.bind is not None else ""
        # Lock referenced MediaAsset rows in deterministic id order with FOR KEY SHARE so
        # concurrent usage registrations do not block each other while serializing against
        # MediaRetentionSweeper's FOR UPDATE claim.
        lock_stmt = (
            select(MediaAsset.id)
            .where(
                MediaAsset.tenant_id == tenant_id,
                MediaAsset.id.in_(distinct_ids),
                MediaAsset.deleted_at.is_(None),
                MediaAsset.status != "deleting",
            )
            .order_by(MediaAsset.id.asc())
        )
        if dialect == "postgresql":
            lock_stmt = lock_stmt.with_for_update(key_share=True)
        found_rows = (await db.execute(lock_stmt)).scalars().all()
        found_set = set(found_rows)
        missing = [mid for mid in distinct_ids if mid not in found_set]
        if missing:
            raise ValidationConflictError(
                f"Referenced media asset(s) not found or unavailable for tenant: "
                f"{', '.join(missing)}"
            )

        now = datetime.now(UTC)
        dialect = db.bind.dialect.name if db.bind is not None else ""
        if dialect == "postgresql":
            rows = [
                {
                    "id": new_id("mau"),
                    "tenant_id": tenant_id,
                    "media_asset_id": media_asset_id,
                    "project_id": project_id,
                    "article_id": article_id,
                    "article_version": article_version,
                    "block_index": block_index,
                    "created_at": now,
                    "updated_at": now,
                }
                for block_index, media_asset_id in refs
            ]
            stmt = (
                pg_insert(MediaAssetUsage)
                .values(rows)
                .on_conflict_do_nothing(constraint="uq_media_asset_usages_ref")
            )
            res = await db.execute(stmt)
            return int(getattr(res, "rowcount", 0) or 0)

        inserted = 0
        for block_index, media_asset_id in refs:
            existing = (
                await db.execute(
                    select(MediaAssetUsage.id).where(
                        MediaAssetUsage.tenant_id == tenant_id,
                        MediaAssetUsage.media_asset_id == media_asset_id,
                        MediaAssetUsage.article_id == article_id,
                        MediaAssetUsage.article_version == article_version,
                        MediaAssetUsage.block_index == block_index,
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    MediaAssetUsage(
                        id=new_id("mau"),
                        tenant_id=tenant_id,
                        media_asset_id=media_asset_id,
                        project_id=project_id,
                        article_id=article_id,
                        article_version=article_version,
                        block_index=block_index,
                    )
                )
                inserted += 1
        await db.flush()
        return inserted

    async def find_tenant_sweep_candidates(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        failed_cutoff: datetime,
        deleted_cutoff: datetime,
        stale_deleting_cutoff: datetime,
        orphan_cutoff: datetime,
        limit: int = 25,
    ) -> list[str]:
        active_proc_exists = exists(
            select(MediaProcessingJob.id).where(
                MediaProcessingJob.tenant_id == MediaAsset.tenant_id,
                MediaProcessingJob.media_asset_id == MediaAsset.id,
                MediaProcessingJob.status.in_(("queued", "running")),
            )
        )
        any_usage_exists = exists(
            select(MediaAssetUsage.id).where(
                MediaAssetUsage.tenant_id == MediaAsset.tenant_id,
                MediaAssetUsage.media_asset_id == MediaAsset.id,
            )
        )
        stmt = (
            select(MediaAsset.id)
            .where(
                MediaAsset.tenant_id == tenant_id,
                ~any_usage_exists,
                or_(
                    (
                        (MediaAsset.status == "failed")
                        & MediaAsset.deleted_at.is_(None)
                        & (MediaAsset.updated_at <= failed_cutoff)
                    ),
                    (
                        MediaAsset.deleted_at.is_not(None)
                        & (MediaAsset.status != "deleting")
                        & (MediaAsset.deleted_at <= deleted_cutoff)
                    ),
                    (
                        (MediaAsset.status == "deleting")
                        & (MediaAsset.updated_at <= stale_deleting_cutoff)
                    ),
                    (
                        MediaAsset.status.in_(("uploading", "processing"))
                        & MediaAsset.deleted_at.is_(None)
                        & (MediaAsset.updated_at <= orphan_cutoff)
                        & (~active_proc_exists)
                    ),
                ),
            )
            .order_by(MediaAsset.updated_at.asc())
            .limit(limit)
        )
        return list((await db.execute(stmt)).scalars().all())

    async def claim_asset_for_sweep(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        lease_tag: str,
        failed_cutoff: datetime,
        deleted_cutoff: datetime,
        stale_deleting_cutoff: datetime,
        orphan_cutoff: datetime,
        now: datetime | None = None,
    ) -> tuple[MediaAsset, list[str], str] | None:
        ts = now or datetime.now(UTC)
        stmt = (
            select(MediaAsset)
            .where(
                MediaAsset.id == asset_id,
                MediaAsset.tenant_id == tenant_id,
            )
            .with_for_update(skip_locked=True)
        )
        asset = (await db.execute(stmt)).scalar_one_or_none()
        if asset is None:
            return None

        active_proc = (
            await db.execute(
                select(MediaProcessingJob.id).where(
                    MediaProcessingJob.tenant_id == tenant_id,
                    MediaProcessingJob.media_asset_id == asset.id,
                    MediaProcessingJob.status.in_(("queued", "running")),
                    or_(
                        MediaProcessingJob.lease_expires_at.is_(None),
                        MediaProcessingJob.lease_expires_at >= ts,
                    ),
                )
            )
        ).first()
        if active_proc is not None:
            return None

        active_wp = (
            await db.execute(
                select(WordPressMediaSyncJob.id).where(
                    WordPressMediaSyncJob.tenant_id == tenant_id,
                    WordPressMediaSyncJob.media_asset_id == asset.id,
                    WordPressMediaSyncJob.status.in_(("pending", "queued", "running")),
                )
            )
        ).first()
        if active_wp is not None:
            return None

        eligible = (
            (
                asset.status == "failed"
                and asset.deleted_at is None
                and asset.updated_at <= failed_cutoff
            )
            or (
                asset.deleted_at is not None
                and asset.status != "deleting"
                and asset.deleted_at <= deleted_cutoff
            )
            or (asset.status == "deleting" and asset.updated_at <= stale_deleting_cutoff)
            or (
                asset.status in ("uploading", "processing")
                and asset.deleted_at is None
                and asset.updated_at <= orphan_cutoff
            )
        )
        if not eligible:
            return None

        if await self.count_all_usages(db, tenant_id=tenant_id, asset_id=asset.id) > 0:
            return None

        keys: list[str] = [asset.original_object_key]
        for variant in (asset.variants_json or {}).values():
            if isinstance(variant, dict) and isinstance(variant.get("key"), str):
                k = variant["key"].strip()
                if k and k not in keys:
                    keys.append(k)

        prev_status = asset.status
        asset.status = "deleting"
        asset.error_code = lease_tag
        asset.error_message = None
        asset.updated_at = ts

        # Fence and invalidate any non-terminal processing jobs on this asset (whose leases
        # have already expired) so a stale worker cannot complete, fail, or write objects.
        fenced_job_ids = list(
            (
                await db.execute(
                    select(MediaProcessingJob.id).where(
                        MediaProcessingJob.tenant_id == tenant_id,
                        MediaProcessingJob.media_asset_id == asset.id,
                        MediaProcessingJob.status.in_(("queued", "running")),
                    )
                )
            )
            .scalars()
            .all()
        )
        if fenced_job_ids:
            await db.execute(
                update(MediaProcessingJob)
                .where(
                    MediaProcessingJob.tenant_id == tenant_id,
                    MediaProcessingJob.id.in_(fenced_job_ids),
                )
                .values(
                    status="failed",
                    fencing_token=MediaProcessingJob.fencing_token + 1,
                    lease_expires_at=None,
                    error_code="sweeper_claimed",
                    error_message="Asset claimed for retention sweep.",
                    completed_at=ts,
                    updated_at=ts,
                )
            )
            await db.execute(
                update(MediaProcessingDispatch)
                .where(
                    MediaProcessingDispatch.tenant_id == tenant_id,
                    MediaProcessingDispatch.job_id.in_(fenced_job_ids),
                )
                .values(status="done", lease_expires_at=None)
            )

        await db.flush()
        return asset, keys, prev_status

    async def record_sweep_partial_failure(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        lease_tag: str,
        failed_keys: list[str],
        now: datetime | None = None,
    ) -> bool:
        ts = now or datetime.now(UTC)
        res = await db.execute(
            update(MediaAsset)
            .where(
                MediaAsset.id == asset_id,
                MediaAsset.tenant_id == tenant_id,
                MediaAsset.status == "deleting",
                MediaAsset.error_code == lease_tag,
            )
            .values(
                error_message=f"MinIO cleanup incomplete for: {', '.join(failed_keys)}",
                updated_at=ts,
            )
        )
        return int(getattr(res, "rowcount", 0) or 0) > 0

    async def finalize_asset_purge(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        lease_tag: str,
        actor: str,
        details_json: dict[str, Any],
    ) -> bool:
        asset = (
            await db.execute(
                select(MediaAsset)
                .where(
                    MediaAsset.id == asset_id,
                    MediaAsset.tenant_id == tenant_id,
                    MediaAsset.status == "deleting",
                    MediaAsset.error_code == lease_tag,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if asset is None:
            return False
        if await self.count_all_usages(db, tenant_id=tenant_id, asset_id=asset_id) > 0:
            asset.status = "archived" if asset.deleted_at is not None else "ready"
            asset.error_code = None
            asset.error_message = None
            asset.updated_at = datetime.now(UTC)
            await db.flush()
            return False

        await self.append_audit_event(
            db,
            tenant_id=tenant_id,
            media_asset_id=asset_id,
            actor=actor,
            action="delete",
            details_json=details_json,
        )
        res = await db.execute(
            delete(MediaAsset).where(
                MediaAsset.id == asset_id,
                MediaAsset.tenant_id == tenant_id,
                MediaAsset.status == "deleting",
                MediaAsset.error_code == lease_tag,
            )
        )
        return int(getattr(res, "rowcount", 0) or 0) > 0

    async def soft_delete_asset(
        self, db: AsyncSession, *, tenant_id: str, asset: MediaAsset
    ) -> MediaAsset:
        now = datetime.now(UTC)
        asset.status = "archived"
        asset.deleted_at = now
        asset.updated_at = now
        await db.flush()
        return asset

    async def append_audit_event(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        media_asset_id: str,
        actor: str,
        action: str,
        details_json: dict[str, Any] | None = None,
    ) -> MediaAuditEvent:
        ev = MediaAuditEvent(
            id=new_id("mae"),
            tenant_id=tenant_id,
            media_asset_id=media_asset_id,
            actor=actor,
            action=action,
            details_json=details_json or {},
        )
        db.add(ev)
        await db.flush()
        return ev
