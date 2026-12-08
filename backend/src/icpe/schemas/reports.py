"""Frozen Pydantic contracts for CP-06 operational analytics and reporting."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ReportType = Literal["production", "search"]
ReportExportType = Literal["production", "search", "ai_cost"]
ReportExportFormat = Literal["csv", "json"]
ServiceHealthStatus = Literal["ok", "degraded", "not_configured"]

DEFAULT_REPORT_RANGE_DAYS = 30
MAX_REPORT_RANGE_DAYS = 365
MAX_REPORT_TOP_LIMIT = 100
CSV_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r", "\n")


class OverviewStageCount(BaseModel):
    model_config = ConfigDict(frozen=True)

    stage: str
    count: int = Field(ge=0)


class OverviewKpis(BaseModel):
    model_config = ConfigDict(frozen=True)

    total_projects: int = Field(ge=0)
    projects_by_stage: list[OverviewStageCount] = Field(default_factory=list)
    articles_generated: int = Field(ge=0)
    articles_approved: int = Field(ge=0)
    wp_drafts_synced: int = Field(ge=0)
    wp_drafts_attention: int = Field(ge=0)
    media_assets_active: int = Field(ge=0)
    media_bytes_used: int = Field(ge=0)
    media_quota_bytes: int = Field(gt=0)
    media_quota_count: int = Field(gt=0)


class OverviewRecentProject(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    tenant_id: str
    site_id: str
    title: str
    status: str
    updated_at: datetime


class OverviewActivityItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    tenant_id: str
    event_type: str
    actor: str | None = None
    target: str
    created_at: datetime


class OverviewServiceHealth(BaseModel):
    model_config = ConfigDict(frozen=True)

    postgresql: ServiceHealthStatus
    redis: ServiceHealthStatus
    minio: ServiceHealthStatus
    ai_providers_configured: int = Field(ge=0)


class OverviewReportRead(BaseModel):
    """Frozen response contract for GET /api/v1/reports/overview."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    generated_at: datetime
    kpis: OverviewKpis
    recent_projects: list[OverviewRecentProject] = Field(default_factory=list)
    recent_activity: list[OverviewActivityItem] = Field(default_factory=list)
    service_health: OverviewServiceHealth


class ProductionThroughputPoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    date: date
    briefs_created: int = Field(ge=0)
    articles_generated: int = Field(ge=0)
    wp_drafts_synced: int = Field(ge=0)


class AiCostByCapabilityItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    capability: str
    request_count: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    total_cost_usd: float = Field(ge=0.0)


class AiCostByProviderItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider_name: str
    request_count: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    total_cost_usd: float = Field(ge=0.0)
    error_rate: float = Field(ge=0.0, le=1.0)
    fallback_rate: float = Field(ge=0.0, le=1.0)


class WpDeliverySummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    synced: int = Field(ge=0)
    pending: int = Field(ge=0)
    failed: int = Field(ge=0)
    requires_attention: int = Field(ge=0)


class ProductionReportRead(BaseModel):
    """Frozen response contract for GET /api/v1/reports/production."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    site_id: str | None = None
    date_from: date
    date_to: date
    throughput_series: list[ProductionThroughputPoint] = Field(default_factory=list)
    wp_delivery_summary: WpDeliverySummary


class AiCostsReportRead(BaseModel):
    """Frozen response contract for admin-only GET /api/v1/reports/ai-costs."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    date_from: date
    date_to: date
    total_requests: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    total_cost_usd: float = Field(ge=0.0)
    ai_cost_by_capability: list[AiCostByCapabilityItem] = Field(default_factory=list)
    ai_cost_by_provider: list[AiCostByProviderItem] = Field(default_factory=list)


class SearchTotals(BaseModel):
    model_config = ConfigDict(frozen=True)

    clicks: int = Field(ge=0)
    impressions: int = Field(ge=0)
    avg_ctr: float = Field(ge=0.0)
    avg_position: float = Field(ge=0.0)


class SearchDailyPoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    date: date
    clicks: int = Field(ge=0)
    impressions: int = Field(ge=0)
    avg_ctr: float = Field(ge=0.0)
    avg_position: float = Field(ge=0.0)


class SearchTopPageItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    page_id: str
    url: str
    title: str | None = None
    clicks: int = Field(ge=0)
    impressions: int = Field(ge=0)
    avg_ctr: float = Field(ge=0.0)
    avg_position: float = Field(ge=0.0)


class SearchTopQueryItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    keyword_id: str
    query: str
    clicks: int = Field(ge=0)
    impressions: int = Field(ge=0)
    avg_ctr: float = Field(ge=0.0)
    avg_position: float = Field(ge=0.0)


class SearchReportRead(BaseModel):
    """Frozen response contract for GET /api/v1/reports/search."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    site_id: str | None = None
    date_from: date
    date_to: date
    totals: SearchTotals
    daily_series: list[SearchDailyPoint] = Field(default_factory=list)
    top_pages: list[SearchTopPageItem] = Field(default_factory=list)
    top_queries: list[SearchTopQueryItem] = Field(default_factory=list)
