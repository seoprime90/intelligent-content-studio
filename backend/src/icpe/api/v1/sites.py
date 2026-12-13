"""Site management and encrypted integration configuration endpoints."""

from __future__ import annotations

import contextlib
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_site_repo
from icpe.db import Site, SiteIntegration
from icpe.events import DomainEventType, event_bus
from icpe.integrations import GoogleSearchConsoleAdapter, WordPressRestAdapter
from icpe.integrations.gsc import (
    GscCredentialFormatError,
    normalize_and_validate_service_account_info,
)
from icpe.repositories import SiteRepository
from icpe.repositories.wp_capabilities import WordPressCapabilityRepository
from icpe.schemas.sites import (
    GscIntegrationConfig,
    RankMathIntegrationConfig,
    SiteCreate,
    SiteIntegrationRead,
    SiteRead,
    SiteUpdate,
    WordPressIntegrationConfig,
)
from icpe.security import (
    CredentialVault,
    TenantContext,
    get_tenant_db,
    require_roles,
)
from icpe.services.wp_discovery_service import WordPressDiscoveryService

router = APIRouter(prefix="/sites", tags=["sites"])


def _to_integration_read(i: SiteIntegration) -> SiteIntegrationRead:
    return SiteIntegrationRead(
        id=i.id,
        site_id=i.site_id,
        tenant_id=i.tenant_id,
        provider=i.provider,
        status=i.status,
        config_summary=CredentialVault.redact_summary(i.config_json or {}),
        has_credentials=bool(i.encrypted_credentials),
        last_checked_at=i.last_checked_at,
        last_error=i.last_error,
    )


def _to_site_read(s: Site) -> SiteRead:
    return SiteRead(
        site_id=s.id,
        tenant_id=s.tenant_id,
        name=s.name,
        domain=s.domain,
        base_url=s.base_url,
        cms_type=s.cms_type,
        language=s.language,
        status=s.status,
        last_sync_at=s.last_sync_at,
        integrations=[_to_integration_read(i) for i in s.integrations],
    )


@router.get("", response_model=list[SiteRead])
async def list_sites(
    ctx: Annotated[TenantContext, Depends(require_roles("owner", "admin", "editor", "viewer"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    repo: Annotated[SiteRepository, Depends(get_site_repo)],
) -> list[SiteRead]:
    sites = await repo.list_sites(db, ctx.tenant_id)
    return [_to_site_read(s) for s in sites]


@router.post("", response_model=SiteRead, status_code=status.HTTP_201_CREATED)
async def create_site(
    body: SiteCreate,
    ctx: Annotated[TenantContext, Depends(require_roles("owner", "admin", authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    repo: Annotated[SiteRepository, Depends(get_site_repo)],
) -> SiteRead:
    site = await repo.create_site(
        db,
        tenant_id=ctx.tenant_id,
        name=body.name,
        domain=body.domain,
        base_url=body.base_url,
        cms_type=body.cms_type,
        language=body.language,
    )
    await event_bus.publish(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site.id,
        event_type=DomainEventType.SITE_CREATED,
        aggregate_type="site",
        aggregate_id=site.id,
        payload={"domain": site.domain, "name": site.name},
        actor=ctx.actor,
    )
    await db.commit()
    return _to_site_read(site)


@router.get("/{site_id}", response_model=SiteRead)
async def get_site(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles("owner", "admin", "editor", "viewer"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    repo: Annotated[SiteRepository, Depends(get_site_repo)],
) -> SiteRead:
    site = await repo.get_site(db, ctx.tenant_id, site_id)
    return _to_site_read(site)


@router.patch("/{site_id}", response_model=SiteRead)
async def update_site(
    site_id: str,
    body: SiteUpdate,
    ctx: Annotated[TenantContext, Depends(require_roles("owner", "admin", authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    repo: Annotated[SiteRepository, Depends(get_site_repo)],
) -> SiteRead:
    site = await repo.update_site(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        name=body.name,
        domain=body.domain,
        base_url=body.base_url,
        status=body.status,
        language=body.language,
    )
    await db.commit()
    return _to_site_read(site)


@router.put("/{site_id}/integrations/wordpress", response_model=SiteIntegrationRead)
async def configure_wordpress(
    site_id: str,
    body: WordPressIntegrationConfig,
    ctx: Annotated[TenantContext, Depends(require_roles("owner", "admin", authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    repo: Annotated[SiteRepository, Depends(get_site_repo)],
) -> SiteIntegrationRead:
    site = await repo.get_site(db, ctx.tenant_id, site_id)
    target_url = (body.base_url or site.base_url).strip().rstrip("/")
    creds_payload = (
        {"username": body.username, "app_password": body.app_password}
        if body.app_password
        else None
    )
    existing = await repo.get_integration(
        db, tenant_id=ctx.tenant_id, site_id=site_id, provider="wordpress"
    )
    effective_creds = creds_payload or (repo.decrypt_credentials(existing) if existing else {})
    adapter = WordPressRestAdapter(
        base_url=target_url,
        username=str(effective_creds.get("username") or body.username),
        app_password=str(effective_creds.get("app_password") or ""),
        verify_ssl=body.verify_ssl,
    )
    check = await adapter.test_connection()
    integration = await repo.upsert_integration(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        provider="wordpress",
        status="connected" if check.ok else "error",
        config_json={
            "base_url": target_url,
            "username": body.username,
            "include_drafts": body.include_drafts,
            "verify_ssl": body.verify_ssl,
        },
        credentials_payload=creds_payload,
        last_error=None if check.ok else check.message,
    )
    discovery_svc = WordPressDiscoveryService(
        site_repo=repo,
        capability_repo=WordPressCapabilityRepository(),
    )
    if check.ok:
        with contextlib.suppress(HTTPException):
            # WordPress itself is connected; discovery error is already recorded on rankmath
            await discovery_svc.discover_site(db, tenant_id=ctx.tenant_id, site_id=site_id)
    else:
        await discovery_svc.sync_rankmath_integration_status(
            db,
            tenant_id=ctx.tenant_id,
            site_id=site_id,
            discovered=None,
            error_message="WordPress connection unavailable",
        )
    await db.commit()
    return _to_integration_read(integration)


@router.put("/{site_id}/integrations/rankmath", response_model=SiteIntegrationRead)
async def configure_rankmath(
    site_id: str,
    body: RankMathIntegrationConfig,
    ctx: Annotated[TenantContext, Depends(require_roles("owner", "admin", authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    repo: Annotated[SiteRepository, Depends(get_site_repo)],
) -> SiteIntegrationRead:
    integration = await repo.upsert_integration(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        provider="rankmath",
        status="connected",
        config_json=body.model_dump(),
        last_error=None,
    )
    await db.commit()
    return _to_integration_read(integration)


@router.put("/{site_id}/integrations/gsc", response_model=SiteIntegrationRead)
async def configure_gsc(
    site_id: str,
    body: GscIntegrationConfig,
    ctx: Annotated[TenantContext, Depends(require_roles("owner", "admin", authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    repo: Annotated[SiteRepository, Depends(get_site_repo)],
) -> SiteIntegrationRead:
    normalized_sa: dict[str, object] | None = None
    if body.service_account_json is not None:
        try:
            normalized_sa = normalize_and_validate_service_account_info(body.service_account_json)
        except GscCredentialFormatError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"GSC credential format error: {exc}",
            ) from exc

    creds_payload = {"service_account_json": normalized_sa} if normalized_sa is not None else None
    existing = await repo.get_integration(
        db, tenant_id=ctx.tenant_id, site_id=site_id, provider="gsc"
    )
    effective_creds = creds_payload or (repo.decrypt_credentials(existing) if existing else {})
    adapter = GoogleSearchConsoleAdapter(
        service_account_info=effective_creds.get("service_account_json")
    )
    check = await adapter.test_connection(body.property_uri)

    # Never overwrite valid existing credentials with invalid new credentials
    err_kind = check.details.get("error_kind")
    if (
        creds_payload is not None
        and not check.ok
        and err_kind in {"credential_format", "oauth_error", "credential_error"}
        and existing is not None
        and existing.status == "connected"
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=check.message,
        )

    integration = await repo.upsert_integration(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        provider="gsc",
        status="connected" if check.ok else "error",
        config_json={
            "property_uri": body.property_uri,
            "default_days": body.default_days,
        },
        credentials_payload=creds_payload,
        last_error=None if check.ok else check.message,
    )
    await db.commit()
    return _to_integration_read(integration)
