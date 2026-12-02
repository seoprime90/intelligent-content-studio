"""Keyword-to-page many-to-many mapping endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_content_repo, get_keyword_repo, get_mapping_service, get_site_repo
from icpe.repositories import ContentPageRepository, KeywordRepository, SiteRepository
from icpe.schemas.keywords import (
    PageKeywordAssignRequest,
    PageKeywordLinkRead,
    PageKeywordReviewRequest,
)
from icpe.security import (
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    get_tenant_db,
    require_roles,
)
from icpe.services import MappingService

router = APIRouter(prefix="/sites/{site_id}/mappings", tags=["mappings"])


@router.get("", response_model=list[PageKeywordLinkRead])
async def list_mappings(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
) -> list[PageKeywordLinkRead]:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    links = await keyword_repo.list_page_keywords(db, tenant_id=ctx.tenant_id, site_id=site_id)
    pages = {
        p.id: p for p in await content_repo.list_pages(db, tenant_id=ctx.tenant_id, site_id=site_id)
    }
    kws = {
        k.id: k
        for k in await keyword_repo.list_keywords(db, tenant_id=ctx.tenant_id, site_id=site_id)
    }

    out: list[PageKeywordLinkRead] = []
    for link in links:
        pg = pages.get(link.page_id)
        kw = kws.get(link.keyword_id)
        if pg is None or kw is None:
            continue
        out.append(
            PageKeywordLinkRead(
                id=link.id,
                page_id=link.page_id,
                page_title=pg.title,
                page_url=pg.url,
                keyword_id=link.keyword_id,
                keyword=kw.display_keyword,
                role=link.role,
                source=link.source,
                confidence=link.confidence,
                review_status=link.review_status,
                reviewed_by=link.reviewed_by,
                reviewed_at=link.reviewed_at,
            )
        )
    return out


@router.post("", response_model=PageKeywordLinkRead, status_code=status.HTTP_201_CREATED)
async def assign_mapping(
    site_id: str,
    body: PageKeywordAssignRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    mapping_svc: Annotated[MappingService, Depends(get_mapping_service)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
) -> PageKeywordLinkRead:
    link = await mapping_svc.assign_keyword_to_page(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        page_id=body.page_id,
        keyword_id=body.keyword_id,
        role=body.role,
        source=body.source,
        confidence=body.confidence,
        review_status=body.review_status,
        actor=ctx.actor,
        replace_existing_primary=body.replace_existing_primary,
    )
    await db.commit()
    pg = await content_repo.get_page(
        db, tenant_id=ctx.tenant_id, site_id=site_id, page_id=link.page_id
    )
    kw = await keyword_repo.get_keyword(
        db, tenant_id=ctx.tenant_id, site_id=site_id, keyword_id=link.keyword_id
    )
    return PageKeywordLinkRead(
        id=link.id,
        page_id=link.page_id,
        page_title=pg.title,
        page_url=pg.url,
        keyword_id=link.keyword_id,
        keyword=kw.display_keyword,
        role=link.role,
        source=link.source,
        confidence=link.confidence,
        review_status=link.review_status,
        reviewed_by=link.reviewed_by,
        reviewed_at=link.reviewed_at,
    )


@router.patch("/{mapping_id}/review", response_model=PageKeywordLinkRead)
async def review_mapping(
    site_id: str,
    mapping_id: str,
    body: PageKeywordReviewRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    mapping_svc: Annotated[MappingService, Depends(get_mapping_service)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
) -> PageKeywordLinkRead:
    link = await mapping_svc.review_mapping(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        mapping_id=mapping_id,
        review_status=body.review_status,
        role=body.role,
        actor=ctx.actor,
    )
    await db.commit()
    pg = await content_repo.get_page(
        db, tenant_id=ctx.tenant_id, site_id=site_id, page_id=link.page_id
    )
    kw = await keyword_repo.get_keyword(
        db, tenant_id=ctx.tenant_id, site_id=site_id, keyword_id=link.keyword_id
    )
    return PageKeywordLinkRead(
        id=link.id,
        page_id=link.page_id,
        page_title=pg.title,
        page_url=pg.url,
        keyword_id=link.keyword_id,
        keyword=kw.display_keyword,
        role=link.role,
        source=link.source,
        confidence=link.confidence,
        review_status=link.review_status,
        reviewed_by=link.reviewed_by,
        reviewed_at=link.reviewed_at,
    )
