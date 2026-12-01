"""ContentPage repository with idempotent URL / external ID deduplication."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.base import utcnow
from icpe.db.models import ContentPage
from icpe.repositories.base import EntityNotFoundError


def normalize_url_path(url: str) -> str:
    parsed = urlparse(url.strip())
    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    return path.lower()


@dataclass(slots=True)
class DiscoveredPageInput:
    external_id: str
    content_type: str
    wp_status: str
    url: str
    canonical_url: str | None
    slug: str
    title: str
    meta_description: str | None
    excerpt: str | None
    categories: list[str]
    tags: list[str]
    published_at: datetime | None
    modified_at: datetime | None
    focus_keyword: str | None
    rank_math_meta: dict[str, Any]
    rankmath_source: str


class ContentPageRepository:
    async def list_pages(
        self, session: AsyncSession, *, tenant_id: str, site_id: str
    ) -> list[ContentPage]:
        res = await session.execute(
            select(ContentPage)
            .where(ContentPage.tenant_id == tenant_id, ContentPage.site_id == site_id)
            .order_by(ContentPage.modified_at.desc().nullslast(), ContentPage.title.asc())
        )
        return list(res.scalars().all())

    async def get_page(
        self, session: AsyncSession, *, tenant_id: str, site_id: str, page_id: str
    ) -> ContentPage:
        res = await session.execute(
            select(ContentPage).where(
                ContentPage.id == page_id,
                ContentPage.tenant_id == tenant_id,
                ContentPage.site_id == site_id,
            )
        )
        page = res.scalar_one_or_none()
        if page is None:
            raise EntityNotFoundError(f"Content page '{page_id}' not found in site '{site_id}'")
        return page

    async def upsert_page(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        item: DiscoveredPageInput,
    ) -> tuple[ContentPage, bool]:
        """Idempotently upsert a page by (site_id, content_type, external_id) or URL.
        Returns (page, is_new).
        """
        res = await session.execute(
            select(ContentPage).where(
                ContentPage.tenant_id == tenant_id,
                ContentPage.site_id == site_id,
                ContentPage.content_type == item.content_type,
                ContentPage.external_id == item.external_id,
            )
        )
        page = res.scalar_one_or_none()
        if page is None:
            res_url = await session.execute(
                select(ContentPage).where(
                    ContentPage.tenant_id == tenant_id,
                    ContentPage.site_id == site_id,
                    ContentPage.url == item.url,
                )
            )
            page = res_url.scalar_one_or_none()

        digest_payload = json.dumps(
            {
                "title": item.title,
                "url": item.url,
                "canonical_url": item.canonical_url,
                "wp_status": item.wp_status,
                "meta_description": item.meta_description,
                "focus_keyword": item.focus_keyword,
                "rank_math_meta": item.rank_math_meta,
            },
            sort_keys=True,
        )
        content_hash = hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()
        now = utcnow()

        if page is None:
            page = ContentPage(
                tenant_id=tenant_id,
                site_id=site_id,
                external_id=item.external_id,
                content_type=item.content_type,
                wp_status=item.wp_status,
                url=item.url,
                canonical_url=item.canonical_url,
                slug=item.slug,
                title=item.title,
                meta_description=item.meta_description,
                excerpt=item.excerpt,
                categories_json=item.categories,
                tags_json=item.tags,
                published_at=item.published_at,
                modified_at=item.modified_at,
                focus_keyword=item.focus_keyword,
                rank_math_meta_json=item.rank_math_meta,
                rankmath_source=item.rankmath_source,
                content_hash=content_hash,
                last_synced_at=now,
            )
            session.add(page)
            await session.flush()
            return page, True

        page.wp_status = item.wp_status
        page.url = item.url
        page.canonical_url = item.canonical_url
        page.slug = item.slug
        page.title = item.title
        page.meta_description = item.meta_description
        page.excerpt = item.excerpt
        page.categories_json = item.categories
        page.tags_json = item.tags
        page.published_at = item.published_at
        page.modified_at = item.modified_at
        page.focus_keyword = item.focus_keyword
        page.rank_math_meta_json = item.rank_math_meta
        page.rankmath_source = item.rankmath_source
        page.content_hash = content_hash
        page.last_synced_at = now
        await session.flush()
        return page, False

    async def build_path_index(
        self, session: AsyncSession, *, tenant_id: str, site_id: str
    ) -> dict[str, ContentPage]:
        pages = await self.list_pages(session, tenant_id=tenant_id, site_id=site_id)
        index: dict[str, ContentPage] = {}
        for p in pages:
            index[normalize_url_path(p.url)] = p
            if p.canonical_url:
                index.setdefault(normalize_url_path(p.canonical_url), p)
        return index
