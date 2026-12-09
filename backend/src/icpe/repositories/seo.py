"""Repositories for CP-03 immutable Article SEO Enrichments & Trusted External Sources."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.models import ArticleSeoEnrichment, TrustedExternalSource
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError


def extract_domain(url: str) -> str:
    """Extract normalized lowercase domain (without leading www.) from a URL or hostname."""
    raw = url.strip()
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    host = (parsed.hostname or "").strip().lower()
    if host.startswith("www."):
        host = host[4:]
    return host


class TrustedSourceRepository:
    """Tenant- and site-scoped curated trusted external domains."""

    async def list_sources(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None = None,
        active_only: bool = True,
    ) -> list[TrustedExternalSource]:
        stmt = select(TrustedExternalSource).where(TrustedExternalSource.tenant_id == tenant_id)
        if site_id is not None:
            stmt = stmt.where(
                or_(
                    TrustedExternalSource.site_id == site_id,
                    TrustedExternalSource.site_id.is_(None),
                )
            )
        if active_only:
            stmt = stmt.where(TrustedExternalSource.is_active.is_(True))
        stmt = stmt.order_by(TrustedExternalSource.domain.asc())
        res = await session.execute(stmt)
        return list(res.scalars().all())

    async def create_source(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None,
        domain: str,
        label: str,
        category: str = "general",
        language: str = "fa",
    ) -> TrustedExternalSource:
        normalized_domain = extract_domain(domain)
        if not normalized_domain or "." not in normalized_domain:
            raise ValidationConflictError(f"Invalid external domain '{domain}'")

        src = TrustedExternalSource(
            tenant_id=tenant_id,
            site_id=site_id,
            domain=normalized_domain,
            label=label.strip(),
            category=category.strip() or "general",
            language=language.strip() or "fa",
            is_active=True,
        )
        session.add(src)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise ValidationConflictError(
                f"Trusted external source '{normalized_domain}' already exists in this scope"
            ) from exc
        return src

    async def delete_source(
        self, session: AsyncSession, *, tenant_id: str, site_id: str, source_id: str
    ) -> None:
        res = await session.execute(
            select(TrustedExternalSource).where(
                TrustedExternalSource.id == source_id,
                TrustedExternalSource.tenant_id == tenant_id,
                TrustedExternalSource.site_id == site_id,
            )
        )
        src = res.scalar_one_or_none()
        if src is None:
            raise EntityNotFoundError(
                f"TrustedExternalSource '{source_id}' not found in site '{site_id}'"
            )
        await session.delete(src)
        await session.flush()


class SeoEnrichmentRepository:
    """All queries strictly scoped by tenant_id."""

    async def get_next_version(
        self, session: AsyncSession, *, tenant_id: str, article_id: str
    ) -> int:
        res = await session.execute(
            select(func.coalesce(func.max(ArticleSeoEnrichment.version), 0)).where(
                ArticleSeoEnrichment.tenant_id == tenant_id,
                ArticleSeoEnrichment.article_id == article_id,
            )
        )
        return int(res.scalar_one()) + 1

    async def list_enrichments(
        self, session: AsyncSession, *, tenant_id: str, project_id: str, article_id: str
    ) -> list[ArticleSeoEnrichment]:
        res = await session.execute(
            select(ArticleSeoEnrichment)
            .where(
                ArticleSeoEnrichment.tenant_id == tenant_id,
                ArticleSeoEnrichment.project_id == project_id,
                ArticleSeoEnrichment.article_id == article_id,
            )
            .order_by(ArticleSeoEnrichment.version.desc(), ArticleSeoEnrichment.created_at.desc())
        )
        return list(res.scalars().all())

    async def get_enrichment(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        seo_id: str,
    ) -> ArticleSeoEnrichment:
        res = await session.execute(
            select(ArticleSeoEnrichment).where(
                ArticleSeoEnrichment.id == seo_id,
                ArticleSeoEnrichment.article_id == article_id,
                ArticleSeoEnrichment.project_id == project_id,
                ArticleSeoEnrichment.tenant_id == tenant_id,
            )
        )
        item = res.scalar_one_or_none()
        if item is None:
            raise EntityNotFoundError(
                f"ArticleSeoEnrichment '{seo_id}' not found for article '{article_id}'"
            )
        return item

    async def get_enrichment_for_update(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        seo_id: str,
    ) -> ArticleSeoEnrichment:
        res = await session.execute(
            select(ArticleSeoEnrichment)
            .where(
                ArticleSeoEnrichment.id == seo_id,
                ArticleSeoEnrichment.article_id == article_id,
                ArticleSeoEnrichment.project_id == project_id,
                ArticleSeoEnrichment.tenant_id == tenant_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        item = res.scalar_one_or_none()
        if item is None:
            raise EntityNotFoundError(
                f"ArticleSeoEnrichment '{seo_id}' not found for article '{article_id}'"
            )
        return item

    async def get_ready_enrichment(
        self, session: AsyncSession, *, tenant_id: str, article_id: str
    ) -> ArticleSeoEnrichment | None:
        res = await session.execute(
            select(ArticleSeoEnrichment).where(
                ArticleSeoEnrichment.tenant_id == tenant_id,
                ArticleSeoEnrichment.article_id == article_id,
                ArticleSeoEnrichment.ready_for_handoff.is_(True),
            )
        )
        return res.scalar_one_or_none()

    async def create_enrichment(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        site_id: str,
        article_id: str,
        version: int,
        seo_title: str,
        meta_description: str,
        slug: str,
        canonical_url: str | None,
        robots_json: dict[str, Any],
        focus_keyword: str,
        secondary_keywords_json: list[str],
        internal_links_json: list[dict[str, Any]],
        external_links_json: list[dict[str, Any]],
        schema_json: dict[str, Any],
        rank_math_payload_json: dict[str, Any],
        seo_score: int,
        validation_results_json: list[dict[str, Any]],
        validation_passed: bool,
        ai_provider_name: str | None = None,
        ai_model_key: str | None = None,
        ai_correlation_id: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        measured_cost_usd: float | None = None,
        estimated_cost_usd: float | None = None,
        cost_basis: str = "unknown",
    ) -> ArticleSeoEnrichment:
        item = ArticleSeoEnrichment(
            tenant_id=tenant_id,
            project_id=project_id,
            site_id=site_id,
            article_id=article_id,
            version=version,
            status="draft",
            ready_for_handoff=False,
            seo_title=seo_title,
            meta_description=meta_description,
            slug=slug,
            canonical_url=canonical_url,
            robots_json=robots_json,
            focus_keyword=focus_keyword,
            secondary_keywords_json=secondary_keywords_json,
            internal_links_json=internal_links_json,
            external_links_json=external_links_json,
            schema_json=schema_json,
            rank_math_payload_json=rank_math_payload_json,
            seo_score=seo_score,
            validation_results_json=validation_results_json,
            validation_passed=validation_passed,
            ai_provider_name=ai_provider_name,
            ai_model_key=ai_model_key,
            ai_correlation_id=ai_correlation_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            measured_cost_usd=measured_cost_usd,
            estimated_cost_usd=estimated_cost_usd,
            cost_basis=cost_basis,
        )
        session.add(item)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise ValidationConflictError(
                f"SEO enrichment version {version} conflict for '{article_id}'; please retry"
            ) from exc
        return item
