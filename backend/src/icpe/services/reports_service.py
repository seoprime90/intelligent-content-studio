"""Operational analytics, reporting, and hardened CSV/JSON export service (CP-06)."""

from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import redis.asyncio as aioredis
from fastapi import HTTPException, status
from minio import Minio
from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.config import Settings
from icpe.db.ai_models import AIProvider, AIRequestLog, AIUsageRecord
from icpe.db.base import utcnow
from icpe.db.media_models import MediaAsset
from icpe.db.models import (
    Article,
    ContentBrief,
    ContentPage,
    ContentProject,
    DomainEvent,
    Keyword,
    KeywordMetric,
)
from icpe.db.wp_models import WordPressPostMapping
from icpe.schemas.reports import (
    DEFAULT_REPORT_RANGE_DAYS,
    MAX_REPORT_RANGE_DAYS,
    MAX_REPORT_TOP_LIMIT,
    AiCostByCapabilityItem,
    AiCostByProviderItem,
    AiCostsReportRead,
    OverviewActivityItem,
    OverviewKpis,
    OverviewRecentProject,
    OverviewReportRead,
    OverviewServiceHealth,
    OverviewStageCount,
    ProductionReportRead,
    ProductionThroughputPoint,
    ReportExportFormat,
    ReportExportType,
    SearchDailyPoint,
    SearchReportRead,
    SearchTopPageItem,
    SearchTopQueryItem,
    SearchTotals,
    ServiceHealthStatus,
    WpDeliverySummary,
)

_FORMULA_TRIGGER_CHARS = frozenset({"=", "+", "-", "@"})
_CONTROL_LEADING_CHARS = frozenset({"\t", "\r", "\n"})
_WP_ATTENTION_STATUSES = ("requires_attention", "failed")
_WP_PENDING_STATUSES = ("pending", "draft_created")


def resolve_report_date_range(
    date_from: date | None,
    date_to: date | None,
) -> tuple[date, date]:
    """Validate and bound reporting date ranges (default 30d, max 365d)."""
    resolved_to = date_to or utcnow().date()
    resolved_from = date_from or (resolved_to - timedelta(days=DEFAULT_REPORT_RANGE_DAYS - 1))
    if resolved_from > resolved_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="date_from must be on or before date_to",
        )
    if (resolved_to - resolved_from).days > MAX_REPORT_RANGE_DAYS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Date range cannot exceed {MAX_REPORT_RANGE_DAYS} days",
        )
    return resolved_from, resolved_to


def _utc_day_bounds(date_from: date, date_to: date) -> tuple[datetime, datetime]:
    """Return inclusive start and exclusive end UTC timestamps for a date window."""
    start_dt = datetime.combine(date_from, time.min, tzinfo=UTC)
    end_dt_exclusive = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=UTC)
    return start_dt, end_dt_exclusive


def _coerce_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def sanitize_csv_cell(value: Any) -> str | int | float:
    """Neutralize CSV/spreadsheet formula injection while preserving typed numbers.

    - Preserves `int` and `float` (including legitimate negative numbers) as numeric values.
    - Neutralizes text cells starting with `\\t`, `\\r`, or `\\n` by prefixing `'`.
    - Inspects the first non-whitespace/control character of text cells and prefixes the
      original text with `'` when it is `=`, `+`, `-`, or `@`.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return value

    cell = str(value)
    if not cell:
        return ""
    if cell[0] in _CONTROL_LEADING_CHARS:
        return f"'{cell}"

    for ch in cell:
        if ch.isspace() or ord(ch) < 32 or unicodedata.category(ch).startswith("C"):
            continue
        if ch in _FORMULA_TRIGGER_CHARS:
            return f"'{cell}"
        break
    return cell


def render_csv_attachment(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    """Serialize headers and rows into a UTF-8 BOM CSV string with sanitized cells."""
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([sanitize_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([sanitize_csv_cell(cell) for cell in row])
    return buf.getvalue()


class ReportsService:
    """Tenant-scoped operational analytics, reporting, and export service."""

    def __init__(self, *, settings: Settings) -> None:
        self._settings = settings

    async def get_overview(self, db: AsyncSession, *, tenant_id: str) -> OverviewReportRead:
        """Return live workspace KPIs, recent projects/activity, and service health."""
        stage_rows = (
            await db.execute(
                select(ContentProject.status, func.count(ContentProject.id))
                .where(ContentProject.tenant_id == tenant_id)
                .group_by(ContentProject.status)
                .order_by(ContentProject.status.asc())
            )
        ).all()
        projects_by_stage = [
            OverviewStageCount(stage=str(row[0]), count=int(row[1])) for row in stage_rows
        ]
        total_projects = sum(item.count for item in projects_by_stage)

        article_agg = (
            await db.execute(
                select(
                    func.count(Article.id),
                    func.coalesce(
                        func.sum(case((Article.status == "approved", 1), else_=0)),
                        0,
                    ),
                ).where(Article.tenant_id == tenant_id)
            )
        ).one()
        articles_generated = int(article_agg[0] or 0)
        articles_approved = int(article_agg[1] or 0)

        wp_agg = (
            await db.execute(
                select(
                    func.coalesce(
                        func.sum(case((WordPressPostMapping.sync_status == "synced", 1), else_=0)),
                        0,
                    ),
                    func.coalesce(
                        func.sum(
                            case(
                                (WordPressPostMapping.sync_status.in_(_WP_ATTENTION_STATUSES), 1),
                                else_=0,
                            )
                        ),
                        0,
                    ),
                ).where(WordPressPostMapping.tenant_id == tenant_id)
            )
        ).one()
        wp_drafts_synced = int(wp_agg[0] or 0)
        wp_drafts_attention = int(wp_agg[1] or 0)

        media_agg = (
            await db.execute(
                select(
                    func.count(MediaAsset.id),
                    func.coalesce(
                        func.sum(MediaAsset.byte_size + MediaAsset.derived_byte_size),
                        0,
                    ),
                ).where(
                    MediaAsset.tenant_id == tenant_id,
                    MediaAsset.deleted_at.is_(None),
                )
            )
        ).one()
        media_assets_active = int(media_agg[0] or 0)
        media_bytes_used = int(media_agg[1] or 0)

        recent_project_rows = (
            (
                await db.execute(
                    select(ContentProject)
                    .where(ContentProject.tenant_id == tenant_id)
                    .order_by(ContentProject.updated_at.desc(), ContentProject.id.desc())
                    .limit(5)
                )
            )
            .scalars()
            .all()
        )
        recent_projects = [
            OverviewRecentProject(
                id=proj.id,
                tenant_id=proj.tenant_id,
                site_id=proj.site_id,
                title=proj.title,
                status=proj.status,
                updated_at=proj.updated_at,
            )
            for proj in recent_project_rows
        ]

        recent_event_rows = (
            (
                await db.execute(
                    select(DomainEvent)
                    .where(DomainEvent.tenant_id == tenant_id)
                    .order_by(DomainEvent.occurred_at.desc(), DomainEvent.id.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        recent_activity = [
            OverviewActivityItem(
                id=evt.id,
                tenant_id=evt.tenant_id,
                event_type=evt.event_type,
                actor=evt.actor,
                target=f"{evt.aggregate_type}:{evt.aggregate_id}",
                created_at=evt.occurred_at,
            )
            for evt in recent_event_rows
        ]

        ai_providers_configured = int(
            (
                await db.execute(
                    select(func.count(AIProvider.id)).where(
                        AIProvider.tenant_id == tenant_id,
                        AIProvider.is_enabled.is_(True),
                    )
                )
            ).scalar_one()
            or 0
        )

        pg_status = await self._check_postgresql_health(db)
        redis_status = await self._check_redis_health()
        minio_status = await self._check_minio_health()

        return OverviewReportRead(
            tenant_id=tenant_id,
            generated_at=utcnow(),
            kpis=OverviewKpis(
                total_projects=total_projects,
                projects_by_stage=projects_by_stage,
                articles_generated=articles_generated,
                articles_approved=articles_approved,
                wp_drafts_synced=wp_drafts_synced,
                wp_drafts_attention=wp_drafts_attention,
                media_assets_active=media_assets_active,
                media_bytes_used=media_bytes_used,
                media_quota_bytes=self._settings.media_tenant_quota_bytes,
                media_quota_count=self._settings.media_tenant_quota_count,
            ),
            recent_projects=recent_projects,
            recent_activity=recent_activity,
            service_health=OverviewServiceHealth(
                postgresql=pg_status,
                redis=redis_status,
                minio=minio_status,
                ai_providers_configured=ai_providers_configured,
            ),
        )

    async def get_production(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        date_from: date,
        date_to: date,
        site_id: str | None = None,
    ) -> ProductionReportRead:
        """Return bounded daily content production throughput and WP delivery summary."""
        start_dt, end_dt_exclusive = _utc_day_bounds(date_from, date_to)
        daily_counts: dict[date, dict[str, int]] = defaultdict(
            lambda: {"briefs": 0, "articles": 0, "wp_synced": 0}
        )

        brief_filters: list[Any] = [
            ContentBrief.tenant_id == tenant_id,
            ContentBrief.created_at >= start_dt,
            ContentBrief.created_at < end_dt_exclusive,
        ]
        article_filters: list[Any] = [
            Article.tenant_id == tenant_id,
            Article.created_at >= start_dt,
            Article.created_at < end_dt_exclusive,
        ]
        wp_sync_ts = func.coalesce(
            WordPressPostMapping.last_synced_at, WordPressPostMapping.updated_at
        )
        wp_range_filters: list[Any] = [
            WordPressPostMapping.tenant_id == tenant_id,
            WordPressPostMapping.updated_at >= start_dt,
            WordPressPostMapping.updated_at < end_dt_exclusive,
        ]
        wp_synced_filters: list[Any] = [
            WordPressPostMapping.tenant_id == tenant_id,
            WordPressPostMapping.sync_status == "synced",
            wp_sync_ts >= start_dt,
            wp_sync_ts < end_dt_exclusive,
        ]

        if site_id is not None:
            brief_filters.append(ContentBrief.site_id == site_id)
            article_filters.append(Article.site_id == site_id)
            wp_range_filters.append(WordPressPostMapping.site_id == site_id)
            wp_synced_filters.append(WordPressPostMapping.site_id == site_id)

        brief_day_expr = func.date(ContentBrief.created_at)
        for day_val, cnt in (
            await db.execute(
                select(brief_day_expr, func.count(ContentBrief.id))
                .where(*brief_filters)
                .group_by(brief_day_expr)
            )
        ).all():
            daily_counts[_coerce_date(day_val)]["briefs"] = int(cnt)

        article_day_expr = func.date(Article.created_at)
        for day_val, cnt in (
            await db.execute(
                select(article_day_expr, func.count(Article.id))
                .where(*article_filters)
                .group_by(article_day_expr)
            )
        ).all():
            daily_counts[_coerce_date(day_val)]["articles"] = int(cnt)

        wp_day_expr = func.date(wp_sync_ts)
        for day_val, cnt in (
            await db.execute(
                select(wp_day_expr, func.count(WordPressPostMapping.id))
                .where(*wp_synced_filters)
                .group_by(wp_day_expr)
            )
        ).all():
            daily_counts[_coerce_date(day_val)]["wp_synced"] = int(cnt)

        throughput_series = [
            ProductionThroughputPoint(
                date=day_key,
                briefs_created=counts["briefs"],
                articles_generated=counts["articles"],
                wp_drafts_synced=counts["wp_synced"],
            )
            for day_key, counts in sorted(daily_counts.items())
        ]

        wp_summary_row = (
            await db.execute(
                select(
                    func.coalesce(
                        func.sum(case((WordPressPostMapping.sync_status == "synced", 1), else_=0)),
                        0,
                    ),
                    func.coalesce(
                        func.sum(
                            case(
                                (WordPressPostMapping.sync_status.in_(_WP_PENDING_STATUSES), 1),
                                else_=0,
                            )
                        ),
                        0,
                    ),
                    func.coalesce(
                        func.sum(case((WordPressPostMapping.sync_status == "failed", 1), else_=0)),
                        0,
                    ),
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    WordPressPostMapping.sync_status == "requires_attention",
                                    1,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ),
                ).where(*wp_range_filters)
            )
        ).one()

        return ProductionReportRead(
            tenant_id=tenant_id,
            site_id=site_id,
            date_from=date_from,
            date_to=date_to,
            throughput_series=throughput_series,
            wp_delivery_summary=WpDeliverySummary(
                synced=int(wp_summary_row[0] or 0),
                pending=int(wp_summary_row[1] or 0),
                failed=int(wp_summary_row[2] or 0),
                requires_attention=int(wp_summary_row[3] or 0),
            ),
        )

    async def get_search(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        date_from: date,
        date_to: date,
        site_id: str | None = None,
        limit: int = 20,
    ) -> SearchReportRead:
        """Return bounded GSC search totals, daily series, and top pages/queries."""
        bounded_limit = max(1, min(limit, MAX_REPORT_TOP_LIMIT))
        filters: list[Any] = [
            KeywordMetric.tenant_id == tenant_id,
            KeywordMetric.metric_date >= date_from,
            KeywordMetric.metric_date <= date_to,
        ]
        if site_id is not None:
            filters.append(KeywordMetric.site_id == site_id)

        weighted_avg_pos = func.coalesce(
            func.sum(KeywordMetric.avg_position * KeywordMetric.impressions)
            / func.nullif(func.sum(KeywordMetric.impressions), 0),
            0.0,
        )

        totals_row = (
            await db.execute(
                select(
                    func.coalesce(func.sum(KeywordMetric.clicks), 0),
                    func.coalesce(func.sum(KeywordMetric.impressions), 0),
                    weighted_avg_pos,
                ).where(*filters)
            )
        ).one()
        total_clicks = int(totals_row[0] or 0)
        total_impressions = int(totals_row[1] or 0)
        total_avg_ctr = (total_clicks / total_impressions) if total_impressions > 0 else 0.0
        total_avg_position = float(totals_row[2] or 0.0)

        daily_rows = (
            await db.execute(
                select(
                    KeywordMetric.metric_date,
                    func.coalesce(func.sum(KeywordMetric.clicks), 0),
                    func.coalesce(func.sum(KeywordMetric.impressions), 0),
                    weighted_avg_pos,
                )
                .where(*filters)
                .group_by(KeywordMetric.metric_date)
                .order_by(KeywordMetric.metric_date.asc())
            )
        ).all()
        daily_series = [
            SearchDailyPoint(
                date=_coerce_date(row[0]),
                clicks=int(row[1] or 0),
                impressions=int(row[2] or 0),
                avg_ctr=(int(row[1] or 0) / int(row[2] or 0)) if int(row[2] or 0) > 0 else 0.0,
                avg_position=float(row[3] or 0.0),
            )
            for row in daily_rows
        ]

        page_rows = (
            await db.execute(
                select(
                    ContentPage.id,
                    ContentPage.url,
                    ContentPage.title,
                    func.coalesce(func.sum(KeywordMetric.clicks), 0).label("clicks_sum"),
                    func.coalesce(func.sum(KeywordMetric.impressions), 0).label("impressions_sum"),
                    weighted_avg_pos,
                )
                .join(ContentPage, KeywordMetric.page_id == ContentPage.id)
                .where(*filters, KeywordMetric.page_id.is_not(None))
                .group_by(ContentPage.id, ContentPage.url, ContentPage.title)
                .order_by(
                    func.coalesce(func.sum(KeywordMetric.clicks), 0).desc(),
                    func.coalesce(func.sum(KeywordMetric.impressions), 0).desc(),
                    ContentPage.id.asc(),
                )
                .limit(bounded_limit)
            )
        ).all()
        top_pages = [
            SearchTopPageItem(
                page_id=str(row[0]),
                url=str(row[1]),
                title=row[2],
                clicks=int(row[3] or 0),
                impressions=int(row[4] or 0),
                avg_ctr=(int(row[3] or 0) / int(row[4] or 0)) if int(row[4] or 0) > 0 else 0.0,
                avg_position=float(row[5] or 0.0),
            )
            for row in page_rows
        ]

        query_rows = (
            await db.execute(
                select(
                    Keyword.id,
                    Keyword.display_keyword,
                    func.coalesce(func.sum(KeywordMetric.clicks), 0),
                    func.coalesce(func.sum(KeywordMetric.impressions), 0),
                    weighted_avg_pos,
                )
                .join(Keyword, KeywordMetric.keyword_id == Keyword.id)
                .where(*filters)
                .group_by(Keyword.id, Keyword.display_keyword)
                .order_by(
                    func.coalesce(func.sum(KeywordMetric.clicks), 0).desc(),
                    func.coalesce(func.sum(KeywordMetric.impressions), 0).desc(),
                    Keyword.id.asc(),
                )
                .limit(bounded_limit)
            )
        ).all()
        top_queries = [
            SearchTopQueryItem(
                keyword_id=str(row[0]),
                query=str(row[1]),
                clicks=int(row[2] or 0),
                impressions=int(row[3] or 0),
                avg_ctr=(int(row[2] or 0) / int(row[3] or 0)) if int(row[3] or 0) > 0 else 0.0,
                avg_position=float(row[4] or 0.0),
            )
            for row in query_rows
        ]

        return SearchReportRead(
            tenant_id=tenant_id,
            site_id=site_id,
            date_from=date_from,
            date_to=date_to,
            totals=SearchTotals(
                clicks=total_clicks,
                impressions=total_impressions,
                avg_ctr=total_avg_ctr,
                avg_position=total_avg_position,
            ),
            daily_series=daily_series,
            top_pages=top_pages,
            top_queries=top_queries,
        )

    async def get_ai_costs(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        date_from: date,
        date_to: date,
        site_id: str | None = None,
    ) -> AiCostsReportRead:
        """Return admin-only AI spend, token usage, capability, and provider metrics."""
        start_dt, end_dt_exclusive = _utc_day_bounds(date_from, date_to)
        usage_filters: list[Any] = [
            AIUsageRecord.tenant_id == tenant_id,
            AIUsageRecord.recorded_at >= start_dt,
            AIUsageRecord.recorded_at < end_dt_exclusive,
        ]
        log_filters: list[Any] = [
            AIRequestLog.tenant_id == tenant_id,
            AIRequestLog.created_at >= start_dt,
            AIRequestLog.created_at < end_dt_exclusive,
        ]
        if site_id is not None:
            usage_filters.append(AIUsageRecord.site_id == site_id)
            log_filters.append(AIRequestLog.site_id == site_id)

        tokens_expr = func.coalesce(AIUsageRecord.input_tokens, 0) + func.coalesce(
            AIUsageRecord.output_tokens, 0
        )
        cost_expr = func.coalesce(
            AIUsageRecord.measured_cost_usd, AIUsageRecord.estimated_cost_usd, 0.0
        )

        cap_rows = (
            await db.execute(
                select(
                    AIUsageRecord.capability,
                    func.count(AIUsageRecord.id),
                    func.coalesce(func.sum(tokens_expr), 0),
                    func.coalesce(func.sum(cost_expr), 0.0),
                )
                .where(*usage_filters)
                .group_by(AIUsageRecord.capability)
                .order_by(
                    func.coalesce(func.sum(cost_expr), 0.0).desc(),
                    AIUsageRecord.capability.asc(),
                )
            )
        ).all()
        by_capability = [
            AiCostByCapabilityItem(
                capability=str(row[0]),
                request_count=int(row[1] or 0),
                total_tokens=int(row[2] or 0),
                total_cost_usd=float(row[3] or 0.0),
            )
            for row in cap_rows
        ]

        log_rows = (
            await db.execute(
                select(
                    AIRequestLog.provider_name,
                    func.count(AIRequestLog.id),
                    func.coalesce(
                        func.sum(case((AIRequestLog.status != "success", 1), else_=0)),
                        0,
                    ),
                    func.coalesce(
                        func.sum(case((AIRequestLog.is_fallback.is_(True), 1), else_=0)),
                        0,
                    ),
                )
                .where(*log_filters)
                .group_by(AIRequestLog.provider_name)
            )
        ).all()
        log_stats: dict[str, tuple[int, int, int]] = {
            str(row[0]): (int(row[1] or 0), int(row[2] or 0), int(row[3] or 0)) for row in log_rows
        }

        provider_rows = (
            await db.execute(
                select(
                    AIUsageRecord.provider_name,
                    func.count(AIUsageRecord.id),
                    func.coalesce(func.sum(tokens_expr), 0),
                    func.coalesce(func.sum(cost_expr), 0.0),
                    func.coalesce(
                        func.sum(case((AIUsageRecord.status != "success", 1), else_=0)),
                        0,
                    ),
                )
                .where(*usage_filters)
                .group_by(AIUsageRecord.provider_name)
                .order_by(
                    func.coalesce(func.sum(cost_expr), 0.0).desc(),
                    AIUsageRecord.provider_name.asc(),
                )
            )
        ).all()

        by_provider: list[AiCostByProviderItem] = []
        for row in provider_rows:
            provider_name = str(row[0])
            req_count = int(row[1] or 0)
            tok_sum = int(row[2] or 0)
            cost_sum = float(row[3] or 0.0)
            usage_err_count = int(row[4] or 0)

            if provider_name in log_stats and log_stats[provider_name][0] > 0:
                log_total, log_err, log_fb = log_stats[provider_name]
                error_rate = min(1.0, max(0.0, log_err / log_total))
                fallback_rate = min(1.0, max(0.0, log_fb / log_total))
            else:
                error_rate = (
                    min(1.0, max(0.0, usage_err_count / req_count)) if req_count > 0 else 0.0
                )
                fallback_rate = 0.0

            by_provider.append(
                AiCostByProviderItem(
                    provider_name=provider_name,
                    request_count=req_count,
                    total_tokens=tok_sum,
                    total_cost_usd=cost_sum,
                    error_rate=error_rate,
                    fallback_rate=fallback_rate,
                )
            )

        total_requests = sum(item.request_count for item in by_capability)
        total_tokens = sum(item.total_tokens for item in by_capability)
        total_cost_usd = sum(item.total_cost_usd for item in by_capability)

        return AiCostsReportRead(
            tenant_id=tenant_id,
            date_from=date_from,
            date_to=date_to,
            total_requests=total_requests,
            total_tokens=total_tokens,
            total_cost_usd=total_cost_usd,
            ai_cost_by_capability=by_capability,
            ai_cost_by_provider=by_provider,
        )

    async def export_report(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        report_type: ReportExportType,
        export_format: ReportExportFormat,
        date_from: date,
        date_to: date,
        site_id: str | None = None,
        limit: int = MAX_REPORT_TOP_LIMIT,
    ) -> tuple[str, str, str]:
        """Generate a sanitized CSV (UTF-8 BOM) or JSON attachment for the requested report."""
        filename = (
            f"icpe-{report_type}-report-"
            f"{date_from.isoformat()}-to-{date_to.isoformat()}.{export_format}"
        )

        if report_type == "production":
            report = await self.get_production(
                db, tenant_id=tenant_id, date_from=date_from, date_to=date_to, site_id=site_id
            )
            if export_format == "json":
                return report.model_dump_json(indent=2), "application/json; charset=utf-8", filename
            csv_body = render_csv_attachment(
                ["date", "briefs_created", "articles_generated", "wp_drafts_synced"],
                [
                    [p.date.isoformat(), p.briefs_created, p.articles_generated, p.wp_drafts_synced]
                    for p in report.throughput_series
                ],
            )
            return csv_body, "text/csv; charset=utf-8", filename

        if report_type == "search":
            search_report = await self.get_search(
                db,
                tenant_id=tenant_id,
                date_from=date_from,
                date_to=date_to,
                site_id=site_id,
                limit=limit,
            )
            if export_format == "json":
                return (
                    search_report.model_dump_json(indent=2),
                    "application/json; charset=utf-8",
                    filename,
                )
            rows: list[list[Any]] = [
                [
                    "daily",
                    pt.date.isoformat(),
                    pt.clicks,
                    pt.impressions,
                    pt.avg_ctr,
                    pt.avg_position,
                ]
                for pt in search_report.daily_series
            ]
            for page in search_report.top_pages:
                rows.append(
                    [
                        "top_page",
                        page.title or page.url,
                        page.clicks,
                        page.impressions,
                        page.avg_ctr,
                        page.avg_position,
                    ]
                )
            for query_item in search_report.top_queries:
                rows.append(
                    [
                        "top_query",
                        query_item.query,
                        query_item.clicks,
                        query_item.impressions,
                        query_item.avg_ctr,
                        query_item.avg_position,
                    ]
                )
            csv_body = render_csv_attachment(
                ["section", "label", "clicks", "impressions", "avg_ctr", "avg_position"],
                rows,
            )
            return csv_body, "text/csv; charset=utf-8", filename

        ai_report = await self.get_ai_costs(
            db, tenant_id=tenant_id, date_from=date_from, date_to=date_to, site_id=site_id
        )
        if export_format == "json":
            return ai_report.model_dump_json(indent=2), "application/json; charset=utf-8", filename
        ai_rows: list[list[Any]] = [
            [
                "capability",
                cap.capability,
                cap.request_count,
                cap.total_tokens,
                cap.total_cost_usd,
                "",
                "",
            ]
            for cap in ai_report.ai_cost_by_capability
        ]
        for prov in ai_report.ai_cost_by_provider:
            ai_rows.append(
                [
                    "provider",
                    prov.provider_name,
                    prov.request_count,
                    prov.total_tokens,
                    prov.total_cost_usd,
                    prov.error_rate,
                    prov.fallback_rate,
                ]
            )
        csv_body = render_csv_attachment(
            [
                "breakdown_type",
                "name",
                "request_count",
                "total_tokens",
                "total_cost_usd",
                "error_rate",
                "fallback_rate",
            ],
            ai_rows,
        )
        return csv_body, "text/csv; charset=utf-8", filename

    async def _check_postgresql_health(self, db: AsyncSession) -> ServiceHealthStatus:
        try:
            await db.execute(text("SELECT 1"))
            return "ok"
        except Exception:
            return "degraded"

    async def _check_redis_health(self) -> ServiceHealthStatus:
        redis_url = self._settings.redis_url.strip()
        if not redis_url:
            return "not_configured"
        client: aioredis.Redis | None = None
        try:
            client = aioredis.from_url(
                redis_url,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
            )
            await client.ping()
            return "ok"
        except Exception:
            return "degraded"
        finally:
            if client is not None:
                with contextlib.suppress(Exception):
                    await client.aclose()

    async def _check_minio_health(self) -> ServiceHealthStatus:
        endpoint = self._settings.minio_endpoint.strip()
        if not endpoint:
            return "not_configured"
        bucket = self._settings.minio_bucket.strip() or "icpe-media"

        def _probe() -> bool:
            client = Minio(
                endpoint,
                access_key=self._settings.minio_access_key,
                secret_key=self._settings.minio_secret_key,
                secure=self._settings.minio_use_ssl,
                region=self._settings.minio_region,
            )
            return bool(client.bucket_exists(bucket))

        try:
            await asyncio.wait_for(asyncio.to_thread(_probe), timeout=1.5)
            return "ok"
        except Exception:
            return "degraded"
