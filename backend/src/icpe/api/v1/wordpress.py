"""WordPress connection testing and read-only capability discovery endpoints."""

from __future__ import annotations

from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import (
    get_wp_discovery_service,
    get_wp_preflight_service,
    get_wp_publish_service,
)
from icpe.db.wp_models import (
    WordPressPostMapping,
    WordPressSiteCapability,
    WordPressSyncEvent,
    WordPressSyncJob,
)
from icpe.schemas.wordpress import (
    WordPressCapabilityRead,
    WordPressConnectionTestResponse,
    WordPressDraftCreateRequest,
    WordPressDraftUpdateRequest,
    WordPressJobResolveRequest,
    WordPressPostMappingRead,
    WordPressPreflightReport,
    WordPressSyncEventRead,
    WordPressSyncJobRead,
)
from icpe.security import ALL_ROLES, EDITOR_ROLES, TenantContext, get_tenant_db, require_roles
from icpe.services.wp_discovery_service import WordPressDiscoveryService
from icpe.services.wp_preflight_service import WpPreflightService
from icpe.services.wp_publish_service import WpPublishService

router = APIRouter(prefix="/sites/{site_id}/wordpress", tags=["wordpress"])
project_router = APIRouter(prefix="/projects/{project_id}/wordpress", tags=["wordpress"])
jobs_router = APIRouter(prefix="/wordpress/jobs", tags=["wordpress"])


def _to_capability_read(cap: WordPressSiteCapability) -> WordPressCapabilityRead:
    mode = cast(Literal["rest_meta", "rankmath_api", "none"], cap.rankmath_advertised_mode)
    return WordPressCapabilityRead(
        id=cap.id,
        tenant_id=cap.tenant_id,
        site_id=cap.site_id,
        wp_version=cap.wp_version,
        rest_api_available=cap.rest_api_available,
        gutenberg_supported=cap.gutenberg_supported,
        post_types=list(cap.post_types_json or []),
        categories=list(cap.categories_json or []),
        tags=list(cap.tags_json or []),
        media_upload_supported=cap.media_upload_supported,
        rankmath_detected=cap.rankmath_detected,
        rankmath_advertised_mode=mode,
        rankmath_write_verified=cap.rankmath_write_verified,
        icpe_correlation_meta_advertised=cap.icpe_correlation_meta_advertised,
        icpe_correlation_meta_verified=cap.icpe_correlation_meta_verified,
        discovered_at=cap.discovered_at,
        updated_at=cap.updated_at,
    )


@router.post("/test", response_model=WordPressConnectionTestResponse)
async def test_wordpress_connection(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles("owner", "admin", authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WordPressDiscoveryService, Depends(get_wp_discovery_service)],
) -> WordPressConnectionTestResponse:
    result = await service.test_connection(db, tenant_id=ctx.tenant_id, site_id=site_id)
    await db.commit()
    return result


@router.post("/discover", response_model=WordPressCapabilityRead)
async def discover_wordpress_capabilities(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WordPressDiscoveryService, Depends(get_wp_discovery_service)],
) -> WordPressCapabilityRead:
    cap = await service.discover_site(db, tenant_id=ctx.tenant_id, site_id=site_id)
    await db.commit()
    return _to_capability_read(cap)


@router.get("/capabilities", response_model=WordPressCapabilityRead)
async def get_wordpress_capabilities(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WordPressDiscoveryService, Depends(get_wp_discovery_service)],
) -> WordPressCapabilityRead:
    cap = await service.get_capabilities(db, tenant_id=ctx.tenant_id, site_id=site_id)
    return _to_capability_read(cap)


@project_router.post("/preflight", response_model=WordPressPreflightReport)
async def run_wordpress_preflight(
    project_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WpPreflightService, Depends(get_wp_preflight_service)],
) -> WordPressPreflightReport:
    return await service.run_preflight(db, tenant_id=ctx.tenant_id, project_id=project_id)


def _to_mapping_read(mapping: WordPressPostMapping) -> WordPressPostMappingRead:
    return WordPressPostMappingRead(
        id=mapping.id,
        tenant_id=mapping.tenant_id,
        site_id=mapping.site_id,
        project_id=mapping.project_id,
        article_id=mapping.article_id,
        article_version=mapping.article_version,
        seo_enrichment_id=mapping.seo_enrichment_id,
        seo_version=mapping.seo_version,
        wp_post_id=mapping.wp_post_id,
        wp_post_type=mapping.wp_post_type,
        requested_status="draft",
        remote_status=mapping.remote_status,
        remote_modified_gmt=mapping.remote_modified_gmt,
        wp_edit_url=mapping.wp_edit_url,
        wp_preview_url=mapping.wp_preview_url,
        sync_status=mapping.sync_status,
        seo_sync_error=mapping.seo_sync_error,
        last_synced_at=mapping.last_synced_at,
        created_at=mapping.created_at,
        updated_at=mapping.updated_at,
    )


def _to_event_read(event: WordPressSyncEvent) -> WordPressSyncEventRead:
    return WordPressSyncEventRead(
        id=event.id,
        tenant_id=event.tenant_id,
        job_id=event.job_id,
        step=event.step,
        status=event.status,
        details_json=dict(event.details_json or {}),
        created_at=event.created_at,
    )


def _to_job_read(
    job: WordPressSyncJob, events: list[WordPressSyncEvent] | None = None
) -> WordPressSyncJobRead:
    return WordPressSyncJobRead(
        id=job.id,
        tenant_id=job.tenant_id,
        site_id=job.site_id,
        project_id=job.project_id,
        article_id=job.article_id,
        article_version=job.article_version,
        seo_enrichment_id=job.seo_enrichment_id,
        seo_version=job.seo_version,
        idempotency_key=job.idempotency_key,
        job_type=job.job_type,
        requested_status="draft",
        status=job.status,
        worker_id=job.worker_id,
        fencing_token=job.fencing_token,
        lease_expires_at=job.lease_expires_at,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        next_retry_at=job.next_retry_at,
        approved_by=job.approved_by,
        approved_at=job.approved_at,
        wp_post_id=job.wp_post_id,
        error_code=job.error_code,
        error_message=job.error_message,
        started_at=job.started_at,
        completed_at=job.completed_at,
        created_at=job.created_at,
        updated_at=job.updated_at,
        events=[_to_event_read(e) for e in (events or [])],
    )


@project_router.post(
    "/drafts",
    response_model=WordPressSyncJobRead,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_wordpress_draft(
    project_id: str,
    body: WordPressDraftCreateRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WpPublishService, Depends(get_wp_publish_service)],
) -> WordPressSyncJobRead:
    job = await service.enqueue_create_draft(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        actor=ctx.actor,
        confirm_draft_only=body.confirm_draft_only,
    )
    return _to_job_read(job)


@project_router.post(
    "/drafts/update",
    response_model=WordPressSyncJobRead,
    status_code=status.HTTP_202_ACCEPTED,
)
async def update_wordpress_draft(
    project_id: str,
    body: WordPressDraftUpdateRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WpPublishService, Depends(get_wp_publish_service)],
) -> WordPressSyncJobRead:
    job = await service.enqueue_update_draft(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        actor=ctx.actor,
        expected_wp_post_id=body.expected_wp_post_id,
        confirm_draft_only=body.confirm_draft_only,
    )
    return _to_job_read(job)


@project_router.post(
    "/seo-sync",
    response_model=WordPressSyncJobRead,
    status_code=status.HTTP_202_ACCEPTED,
)
async def sync_wordpress_seo(
    project_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WpPublishService, Depends(get_wp_publish_service)],
) -> WordPressSyncJobRead:
    job = await service.enqueue_seo_sync(
        db,
        tenant_id=ctx.tenant_id,
        project_id=project_id,
        actor=ctx.actor,
    )
    return _to_job_read(job)


@project_router.get("/mapping", response_model=WordPressPostMappingRead)
async def get_wordpress_mapping(
    project_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WpPublishService, Depends(get_wp_publish_service)],
) -> WordPressPostMappingRead:
    mapping = await service.get_mapping(db, tenant_id=ctx.tenant_id, project_id=project_id)
    return _to_mapping_read(mapping)


@router.get("/jobs", response_model=list[WordPressSyncJobRead])
async def list_site_wordpress_jobs(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WpPublishService, Depends(get_wp_publish_service)],
) -> list[WordPressSyncJobRead]:
    jobs = await service.list_site_jobs(db, tenant_id=ctx.tenant_id, site_id=site_id)
    return [_to_job_read(j) for j in jobs]


@jobs_router.get("/{job_id}", response_model=WordPressSyncJobRead)
async def get_wordpress_job(
    job_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WpPublishService, Depends(get_wp_publish_service)],
) -> WordPressSyncJobRead:
    job, events = await service.get_job_with_events(db, tenant_id=ctx.tenant_id, job_id=job_id)
    return _to_job_read(job, events)


@jobs_router.post("/{job_id}/retry", response_model=WordPressSyncJobRead)
async def retry_wordpress_job(
    job_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WpPublishService, Depends(get_wp_publish_service)],
) -> WordPressSyncJobRead:
    job = await service.retry_job(db, tenant_id=ctx.tenant_id, job_id=job_id, actor=ctx.actor)
    return _to_job_read(job)


@jobs_router.post("/{job_id}/resolve", response_model=WordPressSyncJobRead)
async def resolve_wordpress_job(
    job_id: str,
    body: WordPressJobResolveRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[WpPublishService, Depends(get_wp_publish_service)],
) -> WordPressSyncJobRead:
    job = await service.resolve_job(
        db, tenant_id=ctx.tenant_id, job_id=job_id, actor=ctx.actor, body=body
    )
    return _to_job_read(job)
