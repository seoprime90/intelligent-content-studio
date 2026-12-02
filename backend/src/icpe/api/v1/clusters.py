"""Topic clustering workspace endpoints (auto-cluster, create, move, merge, split, undo)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import (
    get_clustering_service,
    get_intel_repo,
    get_site_repo,
)
from icpe.db import TopicCluster
from icpe.repositories import EntityNotFoundError, IntelligenceRepository, SiteRepository
from icpe.schemas.intelligence import (
    ClusterCreateRequest,
    ClusterEditRequest,
    ClusterHistoryRead,
    ClusterMergeRequest,
    ClusterMoveKeywordRequest,
    ClusterSplitRequest,
    ClusterStatusRequest,
    ClusterWorkspaceRead,
    TopicClusterRead,
)
from icpe.security import (
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    get_tenant_db,
    require_roles,
)
from icpe.services import ClusteringService

router = APIRouter(prefix="/sites/{site_id}/clusters", tags=["clusters"])


async def _build_workspace(
    db: AsyncSession,
    intel_repo: IntelligenceRepository,
    *,
    tenant_id: str,
    site_id: str,
) -> ClusterWorkspaceRead:
    clusters = await intel_repo.list_clusters(db, tenant_id=tenant_id, site_id=site_id)
    versions = await intel_repo.list_cluster_versions(db, tenant_id=tenant_id, site_id=site_id)
    current_ver = versions[0].version if versions else 1
    return ClusterWorkspaceRead(
        version=current_ver,
        clusters=[
            TopicClusterRead(
                id=c.id,
                site_id=c.site_id,
                tenant_id=c.tenant_id,
                name=c.name,
                primary_topic=c.primary_topic,
                keyword_ids=[k.id for k in (c.keywords or [])],
                confidence=c.confidence,
                status=c.status,
                version=c.version,
                source_type=c.source_type,
            )
            for c in clusters
        ],
        history=[
            ClusterHistoryRead(
                version=v.version,
                site_id=v.site_id,
                tenant_id=v.tenant_id,
                action=v.action,
                summary=v.summary,
                actor=v.actor,
                at=v.created_at,
            )
            for v in versions
        ],
    )


@router.get("", response_model=ClusterWorkspaceRead)
async def get_cluster_workspace(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
) -> ClusterWorkspaceRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    return await _build_workspace(db, intel_repo, tenant_id=ctx.tenant_id, site_id=site_id)


@router.post("/auto", response_model=ClusterWorkspaceRead)
async def auto_cluster(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
    cluster_svc: Annotated[ClusteringService, Depends(get_clustering_service)],
) -> ClusterWorkspaceRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    await cluster_svc.auto_cluster_unassigned(
        db, tenant_id=ctx.tenant_id, site_id=site_id, actor=ctx.actor
    )
    await db.commit()
    return await _build_workspace(db, intel_repo, tenant_id=ctx.tenant_id, site_id=site_id)


@router.post("", response_model=ClusterWorkspaceRead, status_code=status.HTTP_201_CREATED)
async def create_cluster(
    site_id: str,
    body: ClusterCreateRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
    cluster_svc: Annotated[ClusteringService, Depends(get_clustering_service)],
) -> ClusterWorkspaceRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    await cluster_svc.create_cluster(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        name=body.name,
        primary_topic=body.primary_topic,
        actor=ctx.actor,
    )
    await db.commit()
    return await _build_workspace(db, intel_repo, tenant_id=ctx.tenant_id, site_id=site_id)


@router.patch("/{cluster_id}", response_model=ClusterWorkspaceRead)
async def edit_cluster(
    site_id: str,
    cluster_id: str,
    body: ClusterEditRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
) -> ClusterWorkspaceRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    res = await db.execute(
        select(TopicCluster).where(
            TopicCluster.id == cluster_id,
            TopicCluster.tenant_id == ctx.tenant_id,
            TopicCluster.site_id == site_id,
        )
    )
    c = res.scalar_one_or_none()
    if c is None:
        raise EntityNotFoundError(f"Cluster '{cluster_id}' not found")
    c.name = body.name.strip()
    if body.primary_topic.strip():
        c.primary_topic = body.primary_topic.strip()
    await db.commit()
    return await _build_workspace(db, intel_repo, tenant_id=ctx.tenant_id, site_id=site_id)


@router.patch("/{cluster_id}/status", response_model=ClusterWorkspaceRead)
async def update_cluster_status(
    site_id: str,
    cluster_id: str,
    body: ClusterStatusRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
) -> ClusterWorkspaceRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    res = await db.execute(
        select(TopicCluster).where(
            TopicCluster.id == cluster_id,
            TopicCluster.tenant_id == ctx.tenant_id,
            TopicCluster.site_id == site_id,
        )
    )
    c = res.scalar_one_or_none()
    if c is None:
        raise EntityNotFoundError(f"Cluster '{cluster_id}' not found")
    c.status = body.status
    await db.commit()
    return await _build_workspace(db, intel_repo, tenant_id=ctx.tenant_id, site_id=site_id)


@router.post("/move", response_model=ClusterWorkspaceRead)
async def move_keyword(
    site_id: str,
    body: ClusterMoveKeywordRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
    cluster_svc: Annotated[ClusteringService, Depends(get_clustering_service)],
) -> ClusterWorkspaceRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    await cluster_svc.move_keyword(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        keyword_id=body.keyword_id,
        to_cluster_id=body.to_cluster_id,
        actor=ctx.actor,
    )
    await db.commit()
    return await _build_workspace(db, intel_repo, tenant_id=ctx.tenant_id, site_id=site_id)


@router.post("/merge", response_model=ClusterWorkspaceRead)
async def merge_clusters(
    site_id: str,
    body: ClusterMergeRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
    cluster_svc: Annotated[ClusteringService, Depends(get_clustering_service)],
) -> ClusterWorkspaceRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    await cluster_svc.merge_clusters(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        cluster_ids=body.cluster_ids,
        name=body.name,
        actor=ctx.actor,
    )
    await db.commit()
    return await _build_workspace(db, intel_repo, tenant_id=ctx.tenant_id, site_id=site_id)


@router.post("/{cluster_id}/split", response_model=ClusterWorkspaceRead)
async def split_cluster(
    site_id: str,
    cluster_id: str,
    body: ClusterSplitRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
    cluster_svc: Annotated[ClusteringService, Depends(get_clustering_service)],
) -> ClusterWorkspaceRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    await cluster_svc.split_cluster(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        cluster_id=cluster_id,
        keyword_ids=body.keyword_ids,
        name=body.name,
        actor=ctx.actor,
    )
    await db.commit()
    return await _build_workspace(db, intel_repo, tenant_id=ctx.tenant_id, site_id=site_id)


@router.post("/undo", response_model=ClusterWorkspaceRead)
async def undo_cluster_change(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
    cluster_svc: Annotated[ClusteringService, Depends(get_clustering_service)],
) -> ClusterWorkspaceRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    await cluster_svc.undo_last(db, tenant_id=ctx.tenant_id, site_id=site_id)
    await db.commit()
    return await _build_workspace(db, intel_repo, tenant_id=ctx.tenant_id, site_id=site_id)
