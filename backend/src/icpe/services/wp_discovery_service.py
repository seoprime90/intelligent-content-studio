"""Application service for read-only WordPress connection testing and discovery."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.models import Site, SiteIntegration
from icpe.db.wp_models import WordPressSiteCapability
from icpe.integrations.wordpress import WordPressDiscoveredCapabilities, WordPressRestAdapter
from icpe.repositories.sites import SiteRepository
from icpe.repositories.wp_capabilities import WordPressCapabilityRepository
from icpe.schemas.wordpress import WordPressConnectionTestResponse
from icpe.security.network import SSRFError, redact_sensitive_dict


class WordPressDiscoveryService:
    """Orchestrates SSRF-guarded WordPress connection checks and capability discovery."""

    def __init__(
        self,
        *,
        site_repo: SiteRepository,
        capability_repo: WordPressCapabilityRepository,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._site_repo = site_repo
        self._capability_repo = capability_repo
        self._http_client = http_client

    async def _build_adapter(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
    ) -> tuple[Site, SiteIntegration | None, WordPressRestAdapter]:
        site = await self._site_repo.get_site(db, tenant_id, site_id)
        integration = await self._site_repo.get_integration(
            db, tenant_id=tenant_id, site_id=site_id, provider="wordpress"
        )
        config = (integration.config_json or {}) if integration is not None else {}
        creds = self._site_repo.decrypt_credentials(integration) if integration is not None else {}
        base_url = str(config.get("base_url") or site.base_url).strip().rstrip("/")
        username = str(creds.get("username") or config.get("username") or "")
        app_password = str(creds.get("app_password") or "")
        verify_ssl = bool(config.get("verify_ssl", True))

        adapter = WordPressRestAdapter(
            base_url=base_url,
            username=username,
            app_password=app_password,
            verify_ssl=verify_ssl,
            client=self._http_client,
        )
        return site, integration, adapter

    async def test_connection(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
    ) -> WordPressConnectionTestResponse:
        _, integration, adapter = await self._build_adapter(
            db, tenant_id=tenant_id, site_id=site_id
        )
        result = await adapter.test_connection()
        if integration is not None:
            integration.last_checked_at = datetime.now(UTC)
            integration.status = "connected" if result.ok else "error"
            integration.last_error = None if result.ok else result.message
            await db.flush()
        return WordPressConnectionTestResponse(
            ok=result.ok,
            provider=result.provider,
            message=result.message,
            details=redact_sensitive_dict(result.details),
        )

    async def sync_rankmath_integration_status(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        discovered: WordPressDiscoveredCapabilities | None,
        error_message: str | None = None,
    ) -> None:
        """Persist accurate Rank Math integration status from WordPress capability discovery."""
        existing = await self._site_repo.get_integration(
            db, tenant_id=tenant_id, site_id=site_id, provider="rankmath"
        )
        cfg = dict(existing.config_json or {}) if existing is not None else {}
        if error_message is not None or discovered is None:
            await self._site_repo.upsert_integration(
                db,
                tenant_id=tenant_id,
                site_id=site_id,
                provider="rankmath",
                status="error",
                config_json=cfg,
                last_error=error_message or "Rank Math capability discovery failed",
            )
            return

        if discovered.rankmath_detected and discovered.rankmath_advertised_mode != "none":
            rm_status = "connected"
            rm_error = None
        else:
            rm_status = "unavailable"
            rm_error = "Rank Math plugin/REST metadata not detected on WordPress site"

        cfg.update(
            {
                "use_rest_meta": discovered.rankmath_advertised_mode == "rest_meta",
                "use_get_head_fallback": True,
                "advertised_mode": discovered.rankmath_advertised_mode,
            }
        )
        await self._site_repo.upsert_integration(
            db,
            tenant_id=tenant_id,
            site_id=site_id,
            provider="rankmath",
            status=rm_status,
            config_json=cfg,
            last_error=rm_error,
        )

    async def discover_site(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
    ) -> WordPressSiteCapability:
        _, _, adapter = await self._build_adapter(db, tenant_id=tenant_id, site_id=site_id)
        try:
            discovered = await adapter.discover_capabilities()
        except SSRFError as exc:
            await self.sync_rankmath_integration_status(
                db,
                tenant_id=tenant_id,
                site_id=site_id,
                discovered=None,
                error_message=f"WordPress discovery blocked by SSRF policy: {exc}",
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"WordPress discovery blocked by SSRF policy: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            await self.sync_rankmath_integration_status(
                db,
                tenant_id=tenant_id,
                site_id=site_id,
                discovered=None,
                error_message=f"WordPress discovery failed: {exc}",
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"WordPress discovery failed: {exc}",
            ) from exc

        cap = await self._capability_repo.upsert_capability(
            db,
            tenant_id=tenant_id,
            site_id=site_id,
            discovered=discovered,
        )
        await self.sync_rankmath_integration_status(
            db,
            tenant_id=tenant_id,
            site_id=site_id,
            discovered=discovered,
        )
        return cap

    async def get_capabilities(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
    ) -> WordPressSiteCapability:
        await self._site_repo.get_site(db, tenant_id, site_id)
        capability = await self._capability_repo.get_by_site(
            db, tenant_id=tenant_id, site_id=site_id
        )
        if capability is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="WordPress capabilities have not been discovered for this site yet.",
            )
        return capability
