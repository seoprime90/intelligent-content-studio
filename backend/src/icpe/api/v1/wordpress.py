"""WordPress connection testing and read-only capability discovery endpoints."""

from __future__ import annotations

from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_wp_discovery_service, get_wp_preflight_service
from icpe.db.wp_models import WordPressSiteCapability
from icpe.schemas.wordpress import (
    WordPressCapabilityRead,
    WordPressConnectionTestResponse,
    WordPressPreflightReport,
)
from icpe.security import ALL_ROLES, EDITOR_ROLES, TenantContext, get_tenant_db, require_roles
from icpe.services.wp_discovery_service import WordPressDiscoveryService
from icpe.services.wp_preflight_service import WpPreflightService

router = APIRouter(prefix="/sites/{site_id}/wordpress", tags=["wordpress"])
project_router = APIRouter(prefix="/projects/{project_id}/wordpress", tags=["wordpress"])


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
