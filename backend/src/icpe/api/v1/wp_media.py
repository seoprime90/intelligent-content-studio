"""CP-05 WordPress Media Library synchronization & recovery API endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_wp_media_service
from icpe.db.media_models import WordPressMediaMapping, WordPressMediaSyncJob
from icpe.schemas.media import (
    WordPressMediaMappingRead,
    WordPressMediaResolveRequest,
    WordPressMediaSyncJobRead,
)
from icpe.security import ALL_ROLES, EDITOR_ROLES, TenantContext, get_tenant_db, require_roles
from icpe.services.wp_media_service import WordPressMediaService

site_router = APIRouter(prefix="/sites/{site_id}", tags=["wordpress-media"])
router = APIRouter(prefix="/wordpress", tags=["wordpress-media"])


def to_wp_media_mapping_read(mapping: WordPressMediaMapping) -> WordPressMediaMappingRead:
    return WordPressMediaMappingRead(
        id=mapping.id,
        tenant_id=mapping.tenant_id,
        site_id=mapping.site_id,
        media_asset_id=mapping.media_asset_id,
        wp_media_object_id=mapping.wp_media_object_id,
        sha256_uploaded=mapping.sha256_uploaded,
        wp_media_id=mapping.wp_media_id,
        wp_source_url=mapping.wp_source_url,
        wp_mime_type=mapping.wp_mime_type,
        sync_status=mapping.sync_status,
        last_error=mapping.last_error,
        last_synced_at=mapping.last_synced_at,
        created_at=mapping.created_at,
        updated_at=mapping.updated_at,
    )


def _to_wp_media_job_read(job: WordPressMediaSyncJob) -> WordPressMediaSyncJobRead:
    return WordPressMediaSyncJobRead(
        id=job.id,
        tenant_id=job.tenant_id,
        site_id=job.site_id,
        media_asset_id=job.media_asset_id,
        status=job.status,
        worker_id=job.worker_id,
        fencing_token=int(job.fencing_token),
        lease_expires_at=job.lease_expires_at,
        attempt_count=int(job.attempt_count),
        max_attempts=int(job.max_attempts),
        next_retry_at=job.next_retry_at,
        approved_by=job.approved_by,
        approved_at=job.approved_at,
        wp_media_id=job.wp_media_id,
        error_code=job.error_code,
        error_message=job.error_message,
        started_at=job.started_at,
        completed_at=job.completed_at,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


@site_router.post(
    "/media/{asset_id}/wordpress-upload",
    response_model=WordPressMediaSyncJobRead,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_wordpress_media_upload(
    site_id: str,
    asset_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WordPressMediaService, Depends(get_wp_media_service)],
) -> WordPressMediaSyncJobRead:
    job = await service.enqueue_media_upload(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        asset_id=asset_id,
        actor=ctx.actor,
    )
    return _to_wp_media_job_read(job)


@site_router.get(
    "/wordpress/media-mappings",
    response_model=list[WordPressMediaMappingRead],
)
async def list_site_wordpress_media_mappings(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WordPressMediaService, Depends(get_wp_media_service)],
    sync_status: str | None = Query(default=None),
) -> list[WordPressMediaMappingRead]:
    mappings = await service.list_site_mappings(
        db, tenant_id=ctx.tenant_id, site_id=site_id, sync_status=sync_status
    )
    return [to_wp_media_mapping_read(m) for m in mappings]


@router.post(
    "/media-mappings/{mapping_id}/resolve",
    response_model=WordPressMediaMappingRead,
)
async def resolve_wordpress_media_mapping(
    mapping_id: str,
    body: WordPressMediaResolveRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WordPressMediaService, Depends(get_wp_media_service)],
) -> WordPressMediaMappingRead:
    mapping = await service.resolve_mapping(
        db,
        tenant_id=ctx.tenant_id,
        mapping_id=mapping_id,
        actor=ctx.actor,
        body=body,
    )
    return to_wp_media_mapping_read(mapping)


@router.get(
    "/media-jobs/{job_id}",
    response_model=WordPressMediaSyncJobRead,
)
async def get_wordpress_media_job(
    job_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WordPressMediaService, Depends(get_wp_media_service)],
) -> WordPressMediaSyncJobRead:
    job = await service.get_job(db, tenant_id=ctx.tenant_id, job_id=job_id)
    return _to_wp_media_job_read(job)


@router.post(
    "/media-jobs/{job_id}/retry",
    response_model=WordPressMediaSyncJobRead,
)
async def retry_wordpress_media_job(
    job_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WordPressMediaService, Depends(get_wp_media_service)],
) -> WordPressMediaSyncJobRead:
    job = await service.retry_job(db, tenant_id=ctx.tenant_id, job_id=job_id)
    return _to_wp_media_job_read(job)
