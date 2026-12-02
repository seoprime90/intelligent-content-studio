"""Keyword database and historical GSC metrics endpoints."""

from __future__ import annotations

from collections import defaultdict
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import (
    get_content_repo,
    get_intel_repo,
    get_keyword_repo,
    get_site_repo,
)
from icpe.events import DomainEventType, event_bus
from icpe.repositories import (
    ContentPageRepository,
    IntelligenceRepository,
    KeywordRepository,
    SiteRepository,
)
from icpe.schemas.common import PaginatedResponse, SearchVolumeRead
from icpe.schemas.keywords import (
    GscMetricsSummary,
    KeywordCreate,
    KeywordMetricPointRead,
    KeywordRead,
    KeywordStatusUpdate,
    PageKeywordLinkRead,
)
from icpe.security import (
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    get_tenant_db,
    require_roles,
)

router = APIRouter(prefix="/sites/{site_id}/keywords", tags=["keywords"])


def _matches_position_band(position: float, band: Literal["1-3", "4-10", "11-20", "20+"]) -> bool:
    if band == "1-3":
        return 1.0 <= position <= 3.0
    if band == "4-10":
        return 3.0 < position <= 10.0
    if band == "11-20":
        return 10.0 < position <= 20.0
    return position > 20.0


def _derive_association(
    links: list[PageKeywordLinkRead],
) -> Literal["primary", "secondary", "unassigned"]:
    if any(lnk.role == "primary" and lnk.review_status != "rejected" for lnk in links):
        return "primary"
    if links:
        return "secondary"
    return "unassigned"


def _sort_key_for_keyword(
    item: KeywordRead,
    sort_by: Literal["keyword", "clicks", "impressions", "ctr", "position", "score"],
    sort_dir: Literal["asc", "desc"],
) -> tuple[bool, float | str]:
    raw: float | str | None
    if sort_by == "keyword":
        raw = item.keyword.lower()
    elif sort_by == "score":
        raw = item.opportunity_score
    elif item.gsc is None:
        raw = None
    elif sort_by == "clicks":
        raw = float(item.gsc.clicks)
    elif sort_by == "impressions":
        raw = float(item.gsc.impressions)
    elif sort_by == "ctr":
        raw = item.gsc.ctr
    else:
        raw = item.gsc.position

    if raw is None:
        return (True, 0.0)
    if isinstance(raw, str):
        return (False, raw)
    return (False, -raw if sort_dir == "desc" else raw)


@router.get("", response_model=PaginatedResponse[KeywordRead])
async def list_keywords(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
    search: str = "",
    status_filter: str | None = Query(default=None, alias="status"),
    cluster_id: str | None = None,
    intent: str | None = None,
    association: Literal["primary", "secondary", "unassigned"] | None = None,
    position_band: Literal["1-3", "4-10", "11-20", "20+"] | None = None,
    sort_by: Literal["keyword", "clicks", "impressions", "ctr", "position", "score"] = "score",
    sort_dir: Literal["asc", "desc"] = "desc",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
) -> PaginatedResponse[KeywordRead]:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    keywords = await keyword_repo.list_keywords(db, tenant_id=ctx.tenant_id, site_id=site_id)
    pages = await content_repo.list_pages(db, tenant_id=ctx.tenant_id, site_id=site_id)
    links = await keyword_repo.list_page_keywords(db, tenant_id=ctx.tenant_id, site_id=site_id)
    metrics = await keyword_repo.list_metrics(db, tenant_id=ctx.tenant_id, site_id=site_id)
    clusters = await intel_repo.list_clusters(db, tenant_id=ctx.tenant_id, site_id=site_id)
    intents = await intel_repo.list_intents(db, tenant_id=ctx.tenant_id, site_id=site_id)

    pages_by_id = {p.id: p for p in pages}
    clusters_by_id = {c.id: c.name for c in clusters}
    intent_by_kw = {i.target_id: i.final_intent for i in intents if i.target_type == "keyword"}

    links_by_kw: dict[str, list[PageKeywordLinkRead]] = defaultdict(list)
    for link in links:
        pg = pages_by_id.get(link.page_id)
        if pg is None:
            continue
        links_by_kw[link.keyword_id].append(
            PageKeywordLinkRead(
                id=link.id,
                page_id=link.page_id,
                page_title=pg.title,
                page_url=pg.url,
                keyword_id=link.keyword_id,
                keyword="",
                role=link.role,
                source=link.source,
                confidence=link.confidence,
                review_status=link.review_status,
                reviewed_by=link.reviewed_by,
                reviewed_at=link.reviewed_at,
            )
        )

    metrics_by_kw: dict[str, dict[str, Any]] = {}
    for m in metrics:
        agg = metrics_by_kw.setdefault(
            m.keyword_id,
            {
                "clicks": 0,
                "impressions": 0,
                "pos_sum": 0.0,
                "count": 0,
                "p_start": m.period_start,
                "p_end": m.period_end,
            },
        )
        agg["clicks"] += m.clicks
        agg["impressions"] += m.impressions
        agg["pos_sum"] += m.avg_position * max(1, m.impressions)
        agg["count"] += max(1, m.impressions)
        agg["p_start"] = min(agg["p_start"], m.period_start)
        agg["p_end"] = max(agg["p_end"], m.period_end)

    term = search.strip().lower()

    candidates: list[KeywordRead] = []
    for k in keywords:
        if term and term not in k.display_keyword.lower() and term not in k.normalized_keyword:
            continue
        if status_filter and k.status != status_filter:
            continue
        if cluster_id and k.cluster_id != cluster_id:
            continue
        kw_intent = intent_by_kw.get(k.id)
        if intent and kw_intent != intent:
            continue

        kw_links = [
            link.model_copy(update={"keyword": k.display_keyword})
            for link in links_by_kw.get(k.id, [])
        ]
        if association and _derive_association(kw_links) != association:
            continue

        agg_opt = metrics_by_kw.get(k.id)
        gsc_summary = None
        if agg_opt and agg_opt["impressions"] > 0:
            ctr = round((agg_opt["clicks"] / agg_opt["impressions"]) * 100.0, 2)
            pos = round(agg_opt["pos_sum"] / agg_opt["count"], 2) if agg_opt["count"] > 0 else 0.0
            gsc_summary = GscMetricsSummary(
                clicks=agg_opt["clicks"],
                impressions=agg_opt["impressions"],
                ctr=ctr,
                position=pos,
                period_start=agg_opt["p_start"],
                period_end=agg_opt["p_end"],
            )

        if position_band is not None and (
            gsc_summary is None or not _matches_position_band(gsc_summary.position, position_band)
        ):
            continue

        sv = (
            SearchVolumeRead(
                value=k.search_volume_value, source=k.search_volume_source or "external"
            )
            if k.search_volume_value is not None
            else None
        )
        opp_breakdown: dict[str, float] = {
            str(bk): float(bv) for bk, bv in (k.opportunity_breakdown_json or {}).items()
        }
        candidates.append(
            KeywordRead(
                id=k.id,
                site_id=k.site_id,
                tenant_id=k.tenant_id,
                keyword=k.display_keyword,
                normalized_keyword=k.normalized_keyword,
                source_name=k.source_name,
                status=k.status,
                cluster_id=k.cluster_id,
                cluster_name=clusters_by_id.get(k.cluster_id) if k.cluster_id else None,
                intent=kw_intent,
                opportunity_score=k.opportunity_score,
                opportunity_breakdown=opp_breakdown,
                gsc=gsc_summary,
                search_volume=sv,
                mappings=kw_links,
            )
        )

    if sort_by == "keyword":
        candidates.sort(key=lambda item: item.keyword.lower(), reverse=(sort_dir == "desc"))
    else:
        candidates.sort(key=lambda item: _sort_key_for_keyword(item, sort_by, sort_dir))

    total = len(candidates)
    start = (page - 1) * page_size
    items = candidates[start : start + page_size]

    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


@router.post("", response_model=KeywordRead, status_code=status.HTTP_201_CREATED)
async def create_keyword(
    site_id: str,
    body: KeywordCreate,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
) -> KeywordRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    kw, is_new = await keyword_repo.upsert_keyword(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        keyword_text=body.keyword,
        source_name=body.source_name,
        status=body.status,
    )
    if is_new:
        await event_bus.publish(
            db,
            tenant_id=ctx.tenant_id,
            site_id=site_id,
            event_type=DomainEventType.KEYWORD_DISCOVERED,
            aggregate_type="keyword",
            aggregate_id=kw.id,
            payload={"keyword": kw.display_keyword, "source": body.source_name},
            actor=ctx.actor,
        )
    await db.commit()
    return KeywordRead(
        id=kw.id,
        site_id=kw.site_id,
        tenant_id=kw.tenant_id,
        keyword=kw.display_keyword,
        normalized_keyword=kw.normalized_keyword,
        source_name=kw.source_name,
        status=kw.status,
        opportunity_score=kw.opportunity_score,
        search_volume=None,
    )


@router.patch("/{keyword_id}/status", response_model=KeywordRead)
async def update_keyword_status(
    site_id: str,
    keyword_id: str,
    body: KeywordStatusUpdate,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
) -> KeywordRead:
    kw = await keyword_repo.update_status(
        db, tenant_id=ctx.tenant_id, site_id=site_id, keyword_id=keyword_id, status=body.status
    )
    await db.commit()
    return KeywordRead(
        id=kw.id,
        site_id=kw.site_id,
        tenant_id=kw.tenant_id,
        keyword=kw.display_keyword,
        normalized_keyword=kw.normalized_keyword,
        source_name=kw.source_name,
        status=kw.status,
        opportunity_score=kw.opportunity_score,
        search_volume=None,
    )


@router.get("/{keyword_id}/metrics", response_model=list[KeywordMetricPointRead])
async def get_keyword_history(
    site_id: str,
    keyword_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
) -> list[KeywordMetricPointRead]:
    await keyword_repo.get_keyword(
        db, tenant_id=ctx.tenant_id, site_id=site_id, keyword_id=keyword_id
    )
    rows = await keyword_repo.list_metrics(
        db, tenant_id=ctx.tenant_id, site_id=site_id, keyword_id=keyword_id
    )
    return [
        KeywordMetricPointRead(
            metric_date=r.metric_date,
            period_start=r.period_start,
            period_end=r.period_end,
            page_id=r.page_id,
            clicks=r.clicks,
            impressions=r.impressions,
            ctr=r.ctr,
            avg_position=r.avg_position,
            source=r.source,
        )
        for r in rows
    ]
