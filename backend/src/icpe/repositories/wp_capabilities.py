"""Tenant-scoped repository for `wordpress_site_capabilities`."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.wp_models import WordPressSiteCapability
from icpe.integrations.wordpress import WordPressDiscoveredCapabilities


class WordPressCapabilityRepository:
    """Data-access layer for WordPress capability snapshots scoped by `tenant_id`."""

    async def get_by_site(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
    ) -> WordPressSiteCapability | None:
        stmt = select(WordPressSiteCapability).where(
            WordPressSiteCapability.tenant_id == tenant_id,
            WordPressSiteCapability.site_id == site_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def upsert_capability(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        discovered: WordPressDiscoveredCapabilities,
    ) -> WordPressSiteCapability:
        existing = await self.get_by_site(db, tenant_id=tenant_id, site_id=site_id)
        if existing is None:
            record = WordPressSiteCapability(
                tenant_id=tenant_id,
                site_id=site_id,
                wp_version=discovered.wp_version,
                rest_api_available=discovered.rest_api_available,
                gutenberg_supported=discovered.gutenberg_supported,
                post_types_json=list(discovered.post_types),
                categories_json=list(discovered.categories),
                tags_json=list(discovered.tags),
                media_upload_supported=discovered.media_upload_supported,
                rankmath_detected=discovered.rankmath_detected,
                rankmath_advertised_mode=discovered.rankmath_advertised_mode,
                rankmath_write_verified=False,
                icpe_correlation_meta_advertised=discovered.icpe_correlation_meta_advertised,
                icpe_correlation_meta_verified=False,
                discovered_at=discovered.discovered_at,
            )
            db.add(record)
            await db.flush()
            return record

        existing.wp_version = discovered.wp_version
        existing.rest_api_available = discovered.rest_api_available
        existing.gutenberg_supported = discovered.gutenberg_supported
        existing.post_types_json = list(discovered.post_types)
        existing.categories_json = list(discovered.categories)
        existing.tags_json = list(discovered.tags)
        existing.media_upload_supported = discovered.media_upload_supported
        existing.rankmath_detected = discovered.rankmath_detected
        existing.rankmath_advertised_mode = discovered.rankmath_advertised_mode
        existing.rankmath_write_verified = False
        existing.icpe_correlation_meta_advertised = discovered.icpe_correlation_meta_advertised
        existing.icpe_correlation_meta_verified = False
        existing.discovered_at = discovered.discovered_at
        await db.flush()
        return existing

    async def mark_correlation_meta_verified(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
    ) -> bool:
        """Promote `icpe_correlation_meta_verified=True` after authenticated write + read-back."""
        existing = await self.get_by_site(db, tenant_id=tenant_id, site_id=site_id)
        if existing is None:
            return False
        existing.icpe_correlation_meta_verified = True
        await db.flush()
        return True

    async def mark_rankmath_write_verified(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        verified: bool,
    ) -> bool:
        """Persist `rankmath_write_verified` after an authenticated write + read-back cycle."""
        existing = await self.get_by_site(db, tenant_id=tenant_id, site_id=site_id)
        if existing is None:
            return False
        existing.rankmath_write_verified = verified
        await db.flush()
        return True
