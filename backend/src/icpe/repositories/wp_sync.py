"""Repository for CP-04 WordPress sync jobs, mappings, audit events, and dispatch."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.models import Tenant
from icpe.db.wp_models import (
    WordPressPostMapping,
    WordPressSyncDispatch,
    WordPressSyncEvent,
    WordPressSyncJob,
)
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError
from icpe.security.network import redact_sensitive_dict


class WordPressSyncRepository:
    """Tenant-scoped persistence and fencing-guarded worker state transitions."""

    @staticmethod
    def compute_idempotency_key(
        *,
        tenant_id: str,
        site_id: str,
        project_id: str,
        article_id: str,
        article_version: int,
        seo_enrichment_id: str,
        seo_version: int,
        job_type: str = "create_draft",
    ) -> str:
        raw = (
            f"{tenant_id}|{site_id}|{project_id}|{article_id}|{article_version}|"
            f"{seo_enrichment_id}|{seo_version}|{job_type}"
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def get_mapping_by_project(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
    ) -> WordPressPostMapping | None:
        stmt = select(WordPressPostMapping).where(
            WordPressPostMapping.tenant_id == tenant_id,
            WordPressPostMapping.project_id == project_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def upsert_mapping(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        project_id: str,
        article_id: str,
        article_version: int,
        seo_enrichment_id: str,
        seo_version: int,
        wp_post_id: str,
        wp_post_type: str,
        remote_status: str | None,
        remote_modified_gmt: str | None,
        wp_edit_url: str | None,
        wp_preview_url: str | None,
        sync_status: str,
        seo_sync_error: str | None = None,
        last_synced_at: datetime | None = None,
    ) -> WordPressPostMapping:
        existing = await self.get_mapping_by_project(db, tenant_id=tenant_id, project_id=project_id)
        now = last_synced_at or datetime.now(UTC)
        if existing is None:
            mapping = WordPressPostMapping(
                tenant_id=tenant_id,
                site_id=site_id,
                project_id=project_id,
                article_id=article_id,
                article_version=article_version,
                seo_enrichment_id=seo_enrichment_id,
                seo_version=seo_version,
                wp_post_id=wp_post_id,
                wp_post_type=wp_post_type,
                requested_status="draft",
                remote_status=remote_status,
                remote_modified_gmt=remote_modified_gmt,
                wp_edit_url=wp_edit_url,
                wp_preview_url=wp_preview_url,
                sync_status=sync_status,
                seo_sync_error=seo_sync_error,
                last_synced_at=now,
            )
            db.add(mapping)
            await db.flush()
            return mapping

        existing.article_id = article_id
        existing.article_version = article_version
        existing.seo_enrichment_id = seo_enrichment_id
        existing.seo_version = seo_version
        existing.wp_post_id = wp_post_id
        existing.wp_post_type = wp_post_type
        existing.requested_status = "draft"
        existing.remote_status = remote_status
        existing.remote_modified_gmt = remote_modified_gmt
        existing.wp_edit_url = wp_edit_url
        existing.wp_preview_url = wp_preview_url
        existing.sync_status = sync_status
        existing.seo_sync_error = seo_sync_error
        existing.last_synced_at = now
        await db.flush()
        return existing

    async def get_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
    ) -> WordPressSyncJob:
        stmt = select(WordPressSyncJob).where(
            WordPressSyncJob.id == job_id,
            WordPressSyncJob.tenant_id == tenant_id,
        )
        job = (await db.execute(stmt)).scalar_one_or_none()
        if job is None:
            raise EntityNotFoundError(f"WordPressSyncJob '{job_id}' not found in tenant scope")
        return job

    async def get_job_by_idempotency_key(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        idempotency_key: str,
    ) -> WordPressSyncJob | None:
        stmt = select(WordPressSyncJob).where(
            WordPressSyncJob.tenant_id == tenant_id,
            WordPressSyncJob.idempotency_key == idempotency_key,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def list_jobs_by_site(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        limit: int = 50,
    ) -> list[WordPressSyncJob]:
        stmt = (
            select(WordPressSyncJob)
            .where(
                WordPressSyncJob.tenant_id == tenant_id,
                WordPressSyncJob.site_id == site_id,
            )
            .order_by(WordPressSyncJob.created_at.desc())
            .limit(limit)
        )
        return list((await db.execute(stmt)).scalars().all())

    async def list_events_for_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
    ) -> list[WordPressSyncEvent]:
        stmt = (
            select(WordPressSyncEvent)
            .where(
                WordPressSyncEvent.tenant_id == tenant_id,
                WordPressSyncEvent.job_id == job_id,
            )
            .order_by(WordPressSyncEvent.created_at.asc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def append_event(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        step: str,
        status: str,
        details_json: dict[str, Any] | None = None,
    ) -> WordPressSyncEvent:
        event = WordPressSyncEvent(
            tenant_id=tenant_id,
            job_id=job_id,
            step=step,
            status=status,
            details_json=redact_sensitive_dict(details_json or {}),
        )
        db.add(event)
        await db.flush()
        return event

    async def _upsert_dispatch(
        self,
        db: AsyncSession,
        *,
        job_id: str,
        tenant_id: str,
        status: str,
        available_at: datetime,
        lease_expires_at: datetime | None,
    ) -> None:
        dialect_name = db.bind.dialect.name if db.bind is not None else ""
        if dialect_name == "postgresql":
            stmt = pg_insert(WordPressSyncDispatch).values(
                job_id=job_id,
                tenant_id=tenant_id,
                status=status,
                available_at=available_at,
                lease_expires_at=lease_expires_at,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[WordPressSyncDispatch.job_id],
                set_={
                    "status": status,
                    "available_at": available_at,
                    "lease_expires_at": lease_expires_at,
                },
            )
            await db.execute(stmt)
            return

        existing = (
            await db.execute(
                select(WordPressSyncDispatch).where(WordPressSyncDispatch.job_id == job_id)
            )
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                WordPressSyncDispatch(
                    job_id=job_id,
                    tenant_id=tenant_id,
                    status=status,
                    available_at=available_at,
                    lease_expires_at=lease_expires_at,
                )
            )
        else:
            existing.status = status
            existing.available_at = available_at
            existing.lease_expires_at = lease_expires_at
        await db.flush()

    async def create_job_with_dispatch(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        project_id: str,
        article_id: str,
        article_version: int,
        seo_enrichment_id: str,
        seo_version: int,
        idempotency_key: str,
        job_type: str,
        approved_by: str,
        wp_post_id: str | None = None,
    ) -> WordPressSyncJob:
        now = datetime.now(UTC)
        job = WordPressSyncJob(
            tenant_id=tenant_id,
            site_id=site_id,
            project_id=project_id,
            article_id=article_id,
            article_version=article_version,
            seo_enrichment_id=seo_enrichment_id,
            seo_version=seo_version,
            idempotency_key=idempotency_key,
            job_type=job_type,
            requested_status="draft",
            status="queued",
            fencing_token=0,
            attempt_count=0,
            max_attempts=4,
            approved_by=approved_by,
            approved_at=now,
            wp_post_id=wp_post_id,
        )
        db.add(job)
        try:
            await db.flush()
        except IntegrityError as exc:
            raise ValidationConflictError(
                "A WordPress sync job is already active or idempotency key already exists."
            ) from exc

        await self._upsert_dispatch(
            db,
            job_id=job.id,
            tenant_id=tenant_id,
            status="queued",
            available_at=now,
            lease_expires_at=None,
        )
        await self.append_event(
            db,
            tenant_id=tenant_id,
            job_id=job.id,
            step="job_queued",
            status="queued",
            details_json={
                "job_type": job_type,
                "article_version": article_version,
                "seo_version": seo_version,
                "approved_by": approved_by,
            },
        )
        return job

    async def fetch_due_dispatch_candidates(
        self,
        db: AsyncSession,
        *,
        now: datetime,
        limit: int = 20,
    ) -> list[tuple[str, str]]:
        """Query global non-sensitive dispatch index for due or expired-lease jobs."""
        stmt = (
            select(WordPressSyncDispatch.job_id, WordPressSyncDispatch.tenant_id)
            .where(
                or_(
                    and_(
                        WordPressSyncDispatch.status == "queued",
                        WordPressSyncDispatch.available_at <= now,
                    ),
                    and_(
                        WordPressSyncDispatch.status == "running",
                        WordPressSyncDispatch.lease_expires_at.is_not(None),
                        WordPressSyncDispatch.lease_expires_at < now,
                    ),
                )
            )
            .order_by(WordPressSyncDispatch.available_at.asc())
            .limit(limit)
        )
        rows = (await db.execute(stmt)).all()
        return [(str(row[0]), str(row[1])) for row in rows]

    async def claim_job_for_tenant(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        worker_id: str,
        lease_seconds: int = 120,
        now: datetime | None = None,
    ) -> WordPressSyncJob | None:
        """Claim a queued or expired-lease job under tenant FORCE RLS + SKIP LOCKED."""
        ts = now or datetime.now(UTC)

        # Validate tenant ownership inside RLS context (Redis/dispatch hints are untrusted).
        tenant_exists = (
            await db.execute(select(Tenant.id).where(Tenant.id == tenant_id))
        ).scalar_one_or_none()
        if tenant_exists is None:
            return None

        stmt = (
            select(WordPressSyncJob)
            .where(
                WordPressSyncJob.id == job_id,
                WordPressSyncJob.tenant_id == tenant_id,
                or_(
                    and_(
                        WordPressSyncJob.status == "queued",
                        or_(
                            WordPressSyncJob.next_retry_at.is_(None),
                            WordPressSyncJob.next_retry_at <= ts,
                        ),
                    ),
                    and_(
                        WordPressSyncJob.status == "running",
                        WordPressSyncJob.lease_expires_at.is_not(None),
                        WordPressSyncJob.lease_expires_at < ts,
                    ),
                ),
            )
            .with_for_update(skip_locked=True)
        )
        job = (await db.execute(stmt)).scalar_one_or_none()
        if job is None:
            return None

        was_reclaimed = job.status == "running"
        lease_until = ts + timedelta(seconds=lease_seconds)
        job.status = "running"
        job.worker_id = worker_id
        job.fencing_token = int(job.fencing_token) + 1
        job.lease_expires_at = lease_until
        job.attempt_count = int(job.attempt_count) + 1
        if job.started_at is None:
            job.started_at = ts

        await db.flush()
        await self._upsert_dispatch(
            db,
            job_id=job.id,
            tenant_id=tenant_id,
            status="running",
            available_at=ts,
            lease_expires_at=lease_until,
        )
        await self.append_event(
            db,
            tenant_id=tenant_id,
            job_id=job.id,
            step="lease_reclaimed" if was_reclaimed else "job_claimed",
            status="running",
            details_json={
                "worker_id": worker_id,
                "fencing_token": job.fencing_token,
                "attempt_count": job.attempt_count,
            },
        )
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
            update(WordPressSyncJob)
            .where(
                WordPressSyncJob.id == job_id,
                WordPressSyncJob.tenant_id == tenant_id,
                WordPressSyncJob.worker_id == worker_id,
                WordPressSyncJob.fencing_token == fencing_token,
                WordPressSyncJob.status == "running",
            )
            .values(lease_expires_at=lease_until, updated_at=ts)
        )
        updated = int(getattr(res, "rowcount", 0) or 0) > 0
        if updated:
            await self._upsert_dispatch(
                db,
                job_id=job_id,
                tenant_id=tenant_id,
                status="running",
                available_at=ts,
                lease_expires_at=lease_until,
            )
        return updated

    async def transition_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        fencing_token: int,
        new_status: str,
        dispatch_status: str,
        wp_post_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        next_retry_at: datetime | None = None,
        completed_at: datetime | None = None,
        step: str,
        details_json: dict[str, Any] | None = None,
    ) -> bool:
        """Atomically transition job + dispatch row guarded by `fencing_token`."""
        ts = datetime.now(UTC)
        values: dict[str, Any] = {
            "status": new_status,
            "error_code": error_code,
            "error_message": error_message,
            "next_retry_at": next_retry_at,
            "lease_expires_at": None,
            "updated_at": ts,
        }
        if wp_post_id is not None:
            values["wp_post_id"] = wp_post_id
        if completed_at is not None:
            values["completed_at"] = completed_at

        res = await db.execute(
            update(WordPressSyncJob)
            .where(
                WordPressSyncJob.id == job_id,
                WordPressSyncJob.tenant_id == tenant_id,
                WordPressSyncJob.fencing_token == fencing_token,
            )
            .values(**values)
        )
        updated = int(getattr(res, "rowcount", 0) or 0) > 0
        if not updated:
            return False

        await self._upsert_dispatch(
            db,
            job_id=job_id,
            tenant_id=tenant_id,
            status=dispatch_status,
            available_at=next_retry_at or ts,
            lease_expires_at=None,
        )
        await self.append_event(
            db,
            tenant_id=tenant_id,
            job_id=job_id,
            step=step,
            status=new_status,
            details_json=details_json,
        )
        return True

    async def requeue_job_for_retry(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job: WordPressSyncJob,
        actor: str,
    ) -> WordPressSyncJob:
        now = datetime.now(UTC)
        job.status = "queued"
        job.next_retry_at = now
        job.lease_expires_at = None
        job.error_code = None
        job.error_message = None
        await db.flush()
        await self._upsert_dispatch(
            db,
            job_id=job.id,
            tenant_id=tenant_id,
            status="queued",
            available_at=now,
            lease_expires_at=None,
        )
        await self.append_event(
            db,
            tenant_id=tenant_id,
            job_id=job.id,
            step="manual_retry_queued",
            status="queued",
            details_json={"actor": actor},
        )
        return job

    async def resolve_attention_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job: WordPressSyncJob,
        new_status: str,
        wp_post_id: str | None,
        actor: str,
        action: str,
        note: str | None,
    ) -> WordPressSyncJob:
        now = datetime.now(UTC)
        job.status = new_status
        job.lease_expires_at = None
        job.completed_at = now
        if wp_post_id is not None:
            job.wp_post_id = wp_post_id
        job.error_code = None
        job.error_message = None
        await db.flush()
        await self._upsert_dispatch(
            db,
            job_id=job.id,
            tenant_id=tenant_id,
            status="done",
            available_at=now,
            lease_expires_at=None,
        )
        await self.append_event(
            db,
            tenant_id=tenant_id,
            job_id=job.id,
            step="manual_resolve",
            status=new_status,
            details_json={
                "actor": actor,
                "action": action,
                "wp_post_id": wp_post_id,
                "note": note,
            },
        )
        return job

    async def reconcile_stale_dispatch(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
    ) -> int:
        """Delete dispatch rows for a tenant whose job is terminal or missing."""
        terminal_statuses = (
            "completed",
            "requires_attention",
            "failed",
            "cancelled",
            "preflight_failed",
        )
        active_job_ids = select(WordPressSyncJob.id).where(
            WordPressSyncJob.tenant_id == tenant_id,
            WordPressSyncJob.status.not_in(terminal_statuses),
        )
        res = await db.execute(
            delete(WordPressSyncDispatch).where(
                WordPressSyncDispatch.tenant_id == tenant_id,
                WordPressSyncDispatch.job_id.not_in(active_job_ids),
            )
        )
        return int(getattr(res, "rowcount", 0) or 0)
