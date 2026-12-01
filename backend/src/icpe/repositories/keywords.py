"""Keyword, M2M PageKeyword, and KeywordMetric repository."""

from __future__ import annotations

import re
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.base import utcnow
from icpe.db.models import Keyword, KeywordMetric, KeywordSource, PageKeyword
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError

_ARABIC_TO_PERSIAN = str.maketrans({"ي": "ی", "ك": "ک", "\u200c": " "})


def normalize_keyword(text_value: str) -> str:
    cleaned = text_value.translate(_ARABIC_TO_PERSIAN).strip().lower()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


class KeywordRepository:
    async def ensure_source(
        self, session: AsyncSession, *, tenant_id: str, site_id: str, provider: str
    ) -> KeywordSource:
        res = await session.execute(
            select(KeywordSource).where(
                KeywordSource.tenant_id == tenant_id,
                KeywordSource.site_id == site_id,
                KeywordSource.provider == provider,
            )
        )
        src = res.scalar_one_or_none()
        if src is None:
            src = KeywordSource(
                tenant_id=tenant_id,
                site_id=site_id,
                provider=provider,
                label=provider.upper(),
                is_active=True,
            )
            session.add(src)
            await session.flush()
        return src

    async def upsert_keyword(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        keyword_text: str,
        source_name: str = "manual",
        status: str = "tracked",
    ) -> tuple[Keyword, bool]:
        norm = normalize_keyword(keyword_text)
        if not norm:
            raise ValidationConflictError("Keyword cannot be empty")
        res = await session.execute(
            select(Keyword).where(
                Keyword.tenant_id == tenant_id,
                Keyword.site_id == site_id,
                Keyword.normalized_keyword == norm,
            )
        )
        kw = res.scalar_one_or_none()
        if kw is not None:
            return kw, False

        src = await self.ensure_source(
            session, tenant_id=tenant_id, site_id=site_id, provider=source_name
        )
        kw = Keyword(
            tenant_id=tenant_id,
            site_id=site_id,
            normalized_keyword=norm,
            display_keyword=keyword_text.strip(),
            source_id=src.id,
            source_name=source_name,
            status=status,
            opportunity_score=0.0,
            opportunity_breakdown_json={},
            search_volume_value=None,
            search_volume_source=None,
        )
        session.add(kw)
        await session.flush()
        return kw, True

    async def list_keywords(
        self, session: AsyncSession, *, tenant_id: str, site_id: str
    ) -> list[Keyword]:
        res = await session.execute(
            select(Keyword)
            .where(Keyword.tenant_id == tenant_id, Keyword.site_id == site_id)
            .order_by(Keyword.opportunity_score.desc(), Keyword.display_keyword.asc())
        )
        return list(res.scalars().all())

    async def get_keyword(
        self, session: AsyncSession, *, tenant_id: str, site_id: str, keyword_id: str
    ) -> Keyword:
        res = await session.execute(
            select(Keyword).where(
                Keyword.id == keyword_id,
                Keyword.tenant_id == tenant_id,
                Keyword.site_id == site_id,
            )
        )
        kw = res.scalar_one_or_none()
        if kw is None:
            raise EntityNotFoundError(f"Keyword '{keyword_id}' not found in site '{site_id}'")
        return kw

    async def update_status(
        self, session: AsyncSession, *, tenant_id: str, site_id: str, keyword_id: str, status: str
    ) -> Keyword:
        kw = await self.get_keyword(
            session, tenant_id=tenant_id, site_id=site_id, keyword_id=keyword_id
        )
        kw.status = status
        await session.flush()
        return kw

    async def list_page_keywords(
        self, session: AsyncSession, *, tenant_id: str, site_id: str
    ) -> list[PageKeyword]:
        res = await session.execute(
            select(PageKeyword).where(
                PageKeyword.tenant_id == tenant_id,
                PageKeyword.site_id == site_id,
            )
        )
        return list(res.scalars().all())

    async def upsert_page_keyword(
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
        actor: str | None = None,
        replace_existing_primary: bool = False,
    ) -> PageKeyword:
        # Enforce explicit primary keyword rule: at most one non-rejected primary keyword per page.
        if role == "primary" and review_status != "rejected":
            res_primary = await session.execute(
                select(PageKeyword).where(
                    PageKeyword.tenant_id == tenant_id,
                    PageKeyword.site_id == site_id,
                    PageKeyword.page_id == page_id,
                    PageKeyword.role == "primary",
                    PageKeyword.review_status != "rejected",
                    PageKeyword.keyword_id != keyword_id,
                )
            )
            existing_primary = res_primary.scalar_one_or_none()
            if existing_primary is not None:
                if not replace_existing_primary:
                    raise ValidationConflictError(
                        "Page already has an active primary keyword; "
                        "set replace_existing_primary=true to demote it to secondary"
                    )
                existing_primary.role = "secondary"
                await session.flush()

        res = await session.execute(
            select(PageKeyword).where(
                PageKeyword.tenant_id == tenant_id,
                PageKeyword.site_id == site_id,
                PageKeyword.page_id == page_id,
                PageKeyword.keyword_id == keyword_id,
            )
        )
        link = res.scalar_one_or_none()
        now = utcnow() if review_status in ("approved", "rejected") else None
        if link is None:
            link = PageKeyword(
                tenant_id=tenant_id,
                site_id=site_id,
                page_id=page_id,
                keyword_id=keyword_id,
                role=role,
                source=source,
                confidence=confidence,
                review_status=review_status,
                reviewed_by=actor if now else None,
                reviewed_at=now,
            )
            session.add(link)
        else:
            link.role = role
            link.source = source
            link.confidence = confidence
            link.review_status = review_status
            if now:
                link.reviewed_by = actor
                link.reviewed_at = now
        await session.flush()
        return link

    async def upsert_metric(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        keyword_id: str,
        page_id: str | None,
        source: str,
        metric_date: date,
        period_start: date,
        period_end: date,
        clicks: int,
        impressions: int,
        ctr: float,
        avg_position: float,
    ) -> tuple[KeywordMetric, bool]:
        query = select(KeywordMetric).where(
            KeywordMetric.tenant_id == tenant_id,
            KeywordMetric.site_id == site_id,
            KeywordMetric.keyword_id == keyword_id,
            KeywordMetric.source == source,
            KeywordMetric.metric_date == metric_date,
            KeywordMetric.period_start == period_start,
            KeywordMetric.period_end == period_end,
        )
        if page_id is None:
            query = query.where(KeywordMetric.page_id.is_(None))
        else:
            query = query.where(KeywordMetric.page_id == page_id)

        res = await session.execute(query)
        row = res.scalar_one_or_none()
        if row is None:
            row = KeywordMetric(
                tenant_id=tenant_id,
                site_id=site_id,
                keyword_id=keyword_id,
                page_id=page_id,
                source=source,
                metric_date=metric_date,
                period_start=period_start,
                period_end=period_end,
                clicks=clicks,
                impressions=impressions,
                ctr=ctr,
                avg_position=avg_position,
            )
            session.add(row)
            await session.flush()
            return row, True

        row.clicks = clicks
        row.impressions = impressions
        row.ctr = ctr
        row.avg_position = avg_position
        await session.flush()
        return row, False

    async def list_metrics(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        keyword_id: str | None = None,
    ) -> list[KeywordMetric]:
        q = select(KeywordMetric).where(
            KeywordMetric.tenant_id == tenant_id,
            KeywordMetric.site_id == site_id,
        )
        if keyword_id is not None:
            q = q.where(KeywordMetric.keyword_id == keyword_id)
        q = q.order_by(KeywordMetric.metric_date.asc())
        res = await session.execute(q)
        return list(res.scalars().all())
