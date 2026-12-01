"""Keyword-to-page M2M mapping service with primary keyword validation rules."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.base import utcnow
from icpe.db.models import PageKeyword
from icpe.events import DomainEventType, event_bus
from icpe.repositories.base import EntityNotFoundError
from icpe.repositories.content import ContentPageRepository
from icpe.repositories.keywords import KeywordRepository


class MappingService:
    def __init__(
        self, content_repo: ContentPageRepository, keyword_repo: KeywordRepository
    ) -> None:
        self._content = content_repo
        self._keywords = keyword_repo

    async def assign_keyword_to_page(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        page_id: str,
        keyword_id: str,
        role: str,
        source: str,
        confidence: float,
        review_status: str,
        actor: str,
        replace_existing_primary: bool = False,
    ) -> PageKeyword:
        await self._content.get_page(session, tenant_id=tenant_id, site_id=site_id, page_id=page_id)
        await self._keywords.get_keyword(
            session, tenant_id=tenant_id, site_id=site_id, keyword_id=keyword_id
        )
        link = await self._keywords.upsert_page_keyword(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            page_id=page_id,
            keyword_id=keyword_id,
            role=role,
            source=source,
            confidence=confidence,
            review_status=review_status,
            actor=actor,
            replace_existing_primary=replace_existing_primary,
        )
        evt_type = (
            DomainEventType.KEYWORD_MAPPING_APPROVED
            if review_status == "approved"
            else DomainEventType.KEYWORD_MAPPING_SUGGESTED
        )
        await event_bus.publish(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            event_type=evt_type,
            aggregate_type="page_keyword",
            aggregate_id=link.id,
            payload={"page_id": page_id, "keyword_id": keyword_id, "role": role},
            actor=actor,
        )
        return link

    async def review_mapping(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        mapping_id: str,
        review_status: str,
        role: str | None,
        actor: str,
    ) -> PageKeyword:
        res = await session.execute(
            select(PageKeyword).where(
                PageKeyword.id == mapping_id,
                PageKeyword.tenant_id == tenant_id,
                PageKeyword.site_id == site_id,
            )
        )
        link = res.scalar_one_or_none()
        if link is None:
            raise EntityNotFoundError(f"Mapping '{mapping_id}' not found")

        target_role = role or link.role
        if target_role == "primary" and review_status != "rejected":
            return await self._keywords.upsert_page_keyword(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                page_id=link.page_id,
                keyword_id=link.keyword_id,
                role="primary",
                source=link.source,
                confidence=link.confidence,
                review_status=review_status,
                actor=actor,
                replace_existing_primary=False,
            )

        link.role = target_role
        link.review_status = review_status
        link.reviewed_by = actor
        link.reviewed_at = utcnow()
        await session.flush()

        if review_status == "approved":
            await event_bus.publish(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                event_type=DomainEventType.KEYWORD_MAPPING_APPROVED,
                aggregate_type="page_keyword",
                aggregate_id=link.id,
                payload={"page_id": link.page_id, "keyword_id": link.keyword_id, "role": link.role},
                actor=actor,
            )
        return link
