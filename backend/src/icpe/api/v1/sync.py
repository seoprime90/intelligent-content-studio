"""Synchronization trigger and sync history endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_intel_repo, get_site_repo, get_sync_service
from icpe.db import SyncJob
from icpe.repositories import IntelligenceRepository, SiteRepository
from icpe.schemas.intelligence import SyncHistoryRead, SyncJobRead, SyncTriggerRequest
from icpe.security import (
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    get_tenant_db,
    require_roles,
)
from icpe.services import SyncService

router = APIRouter(prefix="/sites/{site_id}/sync", tags=["sync"])


def to_sync_job_read(job: SyncJob) -> SyncJobRead:
    return SyncJobRead(
        id=job.id,
        site_id=job.site_id,
        tenant_id=job.tenant_id,
        job_type=job.job_type,
        status=job.status,
        period_start=job.period_start,
        period_end=job.period_end,
        triggered_by=job.triggered_by,
        items_discovered=job.items_discovered,
        items_upserted=job.items_upserted,
        error_message=job.error_message,
        started_at=job.started_at,
        finished_at=job.finished_at,
        created_at=job.created_at,
        history=[
            SyncHistoryRead(
                id=h.id,
                provider=h.provider,
                action=h.action,
                status=h.status,
                records_read=h.records_read,
                records_written=h.records_written,
                details=h.details_json or {},
                recorded_at=h.recorded_at,
            )
            for h in (job.history_entries or [])
        ],
    )


@router.post("", response_model=SyncJobRead, status_code=status.HTTP_201_CREATED)
async def trigger_sync(
    site_id: str,
    body: SyncTriggerRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    sync_svc: Annotated[SyncService, Depends(get_sync_service)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
) -> SyncJobRead:
    job = await sync_svc.run_sync(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        job_type=body.job_type,
        period_start=body.period_start,
        period_end=body.period_end,
        actor=ctx.actor,
    )
    await db.commit()
    jobs = await intel_repo.list_sync_jobs(db, tenant_id=ctx.tenant_id, site_id=site_id)
    hydrated = next((j for j in jobs if j.id == job.id), job)
    return to_sync_job_read(hydrated)


@router.get("/history", response_model=list[SyncJobRead])
async def list_sync_history(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
) -> list[SyncJobRead]:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    jobs = await intel_repo.list_sync_jobs(db, tenant_id=ctx.tenant_id, site_id=site_id)
    return [to_sync_job_read(j) for j in jobs]
