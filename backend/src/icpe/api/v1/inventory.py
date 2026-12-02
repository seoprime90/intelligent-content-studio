"""Content inventory endpoints (WordPress posts/pages + Rank Math metadata)."""

from __future__ import annotations

from collections import defaultdict
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_content_repo, get_keyword_repo, get_site_repo
from icpe.db import get_db
from icpe.repositories import ContentPageRepository, KeywordRepository, SiteRepository
from icpe.schemas.common import PaginatedResponse
from icpe.schemas.content import ContentPageRead
from icpe.security import (
    ALL_ROLES,
    TenantContext,
    require_roles,
)

router = APIRouter(prefix="/sites/{site_id}/inventory", tags=["inventory"])


@router.get("", response_model=PaginatedResponse[ContentPageRead])
async def list_inventory(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
    search: str = "",
    content_type: str | None = None,
    wp_status: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
) -> PaginatedResponse[ContentPageRead]:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    pages = await content_repo.list_pages(db, tenant_id=ctx.tenant_id, site_id=site_id)
    keywords = await keyword_repo.list_keywords(db, tenant_id=ctx.tenant_id, site_id=site_id)
    links = await keyword_repo.list_page_keywords(db, tenant_id=ctx.tenant_id, site_id=site_id)
    metrics = await keyword_repo.list_metrics(db, tenant_id=ctx.tenant_id, site_id=site_id)

    kw_by_id = {k.id: k for k in keywords}
    primary_by_page = {
        link.page_id: link.keyword_id
        for link in links
        if link.role == "primary" and link.review_status != "rejected"
    }
    page_clicks: dict[str, int] = defaultdict(int)
    page_impr: dict[str, int] = defaultdict(int)
    for m in metrics:
        if m.page_id:
            page_clicks[m.page_id] += m.clicks
            page_impr[m.page_id] += m.impressions

    term = search.strip().lower()
    filtered = [
        p
        for p in pages
        if (not term or term in p.title.lower() or term in p.slug.lower() or term in p.url.lower())
        and (not content_type or p.content_type == content_type)
        and (not wp_status or p.wp_status == wp_status)
    ]

    total = len(filtered)
    start = (page - 1) * page_size
    sliced = filtered[start : start + page_size]

    items = []
    for p in sliced:
        pk_id = primary_by_page.get(p.id)
        pk_kw = kw_by_id[pk_id].display_keyword if pk_id and pk_id in kw_by_id else None
        items.append(
            ContentPageRead(
                id=p.id,
                site_id=p.site_id,
                tenant_id=p.tenant_id,
                external_id=p.external_id,
                content_type=p.content_type,
                wp_status=p.wp_status,
                url=p.url,
                canonical_url=p.canonical_url,
                slug=p.slug,
                title=p.title,
                meta_description=p.meta_description,
                excerpt=p.excerpt,
                categories=[str(c) for c in (p.categories_json or [])],
                tags=[str(t) for t in (p.tags_json or [])],
                published_at=p.published_at,
                modified_at=p.modified_at,
                focus_keyword=p.focus_keyword,
                rank_math_meta=p.rank_math_meta_json or {},
                rankmath_source=p.rankmath_source,
                gsc_clicks=page_clicks.get(p.id),
                gsc_impressions=page_impr.get(p.id),
                primary_keyword_id=pk_id,
                primary_keyword=pk_kw,
                last_synced_at=p.last_synced_at,
            )
        )

    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)
