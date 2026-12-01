"""Site and SiteIntegration repository with encrypted credential storage."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from icpe.db.base import utcnow
from icpe.db.models import Site, SiteIntegration
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError, ensure_tenant
from icpe.security.secrets import CredentialVault

DEFAULT_PROVIDERS = ("wordpress", "rankmath", "gsc")


class SiteRepository:
    def __init__(self, vault: CredentialVault) -> None:
        self._vault = vault

    async def list_sites(self, session: AsyncSession, tenant_id: str) -> list[Site]:
        res = await session.execute(
            select(Site)
            .options(selectinload(Site.integrations))
            .where(Site.tenant_id == tenant_id)
            .order_by(Site.created_at.asc())
        )
        return list(res.scalars().all())

    async def get_site(self, session: AsyncSession, tenant_id: str, site_id: str) -> Site:
        res = await session.execute(
            select(Site)
            .options(selectinload(Site.integrations))
            .where(Site.id == site_id, Site.tenant_id == tenant_id)
        )
        site = res.scalar_one_or_none()
        if site is None:
            raise EntityNotFoundError(f"Site '{site_id}' not found")
        return site

    async def create_site(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        name: str,
        domain: str,
        base_url: str | None = None,
        cms_type: str = "wordpress",
        language: str = "fa",
    ) -> Site:
        await ensure_tenant(session, tenant_id)
        existing = await session.execute(
            select(Site).where(Site.tenant_id == tenant_id, Site.domain == domain)
        )
        if existing.scalar_one_or_none() is not None:
            raise ValidationConflictError(f"Site with domain '{domain}' already exists")

        resolved_url = (base_url or f"https://{domain}").strip().rstrip("/")
        site = Site(
            tenant_id=tenant_id,
            name=name.strip(),
            domain=domain,
            base_url=resolved_url,
            cms_type=cms_type,
            language=language,
            status="active",
        )
        session.add(site)
        await session.flush()

        for provider in DEFAULT_PROVIDERS:
            session.add(
                SiteIntegration(
                    tenant_id=tenant_id,
                    site_id=site.id,
                    provider=provider,
                    status="not_connected",
                    config_json={},
                    encrypted_credentials="",
                )
            )
        await session.flush()
        return await self.get_site(session, tenant_id, site.id)

    async def update_site(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        name: str | None = None,
        domain: str | None = None,
        base_url: str | None = None,
        status: str | None = None,
        language: str | None = None,
    ) -> Site:
        site = await self.get_site(session, tenant_id, site_id)
        if name is not None:
            site.name = name.strip()
        if domain is not None:
            site.domain = domain.strip().lower()
        if base_url is not None:
            site.base_url = base_url.strip().rstrip("/")
        if status is not None:
            site.status = status
        if language is not None:
            site.language = language
        await session.flush()
        return await self.get_site(session, tenant_id, site.id)

    async def upsert_integration(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        provider: str,
        status: str,
        config_json: dict[str, Any],
        credentials_payload: dict[str, Any] | None = None,
        last_error: str | None = None,
    ) -> SiteIntegration:
        await self.get_site(session, tenant_id, site_id)
        res = await session.execute(
            select(SiteIntegration).where(
                SiteIntegration.tenant_id == tenant_id,
                SiteIntegration.site_id == site_id,
                SiteIntegration.provider == provider,
            )
        )
        integration = res.scalar_one_or_none()
        if integration is None:
            integration = SiteIntegration(
                tenant_id=tenant_id,
                site_id=site_id,
                provider=provider,
                status=status,
                config_json=config_json,
                encrypted_credentials="",
            )
            session.add(integration)
        else:
            integration.status = status
            integration.config_json = {**integration.config_json, **config_json}

        if credentials_payload is not None:
            integration.encrypted_credentials = self._vault.encrypt_dict(credentials_payload)
        integration.last_checked_at = utcnow()
        integration.last_error = last_error
        await session.flush()
        return integration

    async def get_integration(
        self, session: AsyncSession, *, tenant_id: str, site_id: str, provider: str
    ) -> SiteIntegration | None:
        res = await session.execute(
            select(SiteIntegration).where(
                SiteIntegration.tenant_id == tenant_id,
                SiteIntegration.site_id == site_id,
                SiteIntegration.provider == provider,
            )
        )
        return res.scalar_one_or_none()

    def decrypt_credentials(self, integration: SiteIntegration) -> dict[str, Any]:
        if not integration.encrypted_credentials:
            return {}
        return self._vault.decrypt_dict(integration.encrypted_credentials)
