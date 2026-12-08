/**
 * Frozen TypeScript contracts for CP-06 operational analytics and reporting.
 * Mirrors `backend/src/icpe/schemas/reports.py`.
 */

export type ReportType = "production" | "search";
export type ReportExportType = "production" | "search" | "ai_cost";
export type ReportExportFormat = "csv" | "json";
export type ServiceHealthStatus = "ok" | "degraded" | "not_configured";

export interface OverviewStageCountDto {
  stage: string;
  count: number;
}

export interface OverviewKpisDto {
  total_projects: number;
  projects_by_stage: OverviewStageCountDto[];
  articles_generated: number;
  articles_approved: number;
  wp_drafts_synced: number;
  wp_drafts_attention: number;
  media_assets_active: number;
  media_bytes_used: number;
  media_quota_bytes: number;
  media_quota_count: number;
}

export interface OverviewRecentProjectDto {
  id: string;
  tenant_id: string;
  site_id: string;
  title: string;
  status: string;
  updated_at: string;
}

export interface OverviewActivityItemDto {
  id: string;
  tenant_id: string;
  event_type: string;
  actor: string | null;
  target: string;
  created_at: string;
}

export interface OverviewServiceHealthDto {
  postgresql: ServiceHealthStatus;
  redis: ServiceHealthStatus;
  minio: ServiceHealthStatus;
  ai_providers_configured: number;
}

export interface OverviewReportDto {
  tenant_id: string;
  generated_at: string;
  kpis: OverviewKpisDto;
  recent_projects: OverviewRecentProjectDto[];
  recent_activity: OverviewActivityItemDto[];
  service_health: OverviewServiceHealthDto;
}

export interface ProductionThroughputPointDto {
  date: string;
  briefs_created: number;
  articles_generated: number;
  wp_drafts_synced: number;
}

export interface AiCostByCapabilityItemDto {
  capability: string;
  request_count: number;
  total_tokens: number;
  total_cost_usd: number;
}

export interface AiCostByProviderItemDto {
  provider_name: string;
  request_count: number;
  total_tokens: number;
  total_cost_usd: number;
  error_rate: number;
  fallback_rate: number;
}

export interface WpDeliverySummaryDto {
  synced: number;
  pending: number;
  failed: number;
  requires_attention: number;
}

export interface ProductionReportDto {
  tenant_id: string;
  site_id: string | null;
  date_from: string;
  date_to: string;
  throughput_series: ProductionThroughputPointDto[];
  wp_delivery_summary: WpDeliverySummaryDto;
}

export interface AiCostsReportDto {
  tenant_id: string;
  date_from: string;
  date_to: string;
  total_requests: number;
  total_tokens: number;
  total_cost_usd: number;
  ai_cost_by_capability: AiCostByCapabilityItemDto[];
  ai_cost_by_provider: AiCostByProviderItemDto[];
}

export interface SearchTotalsDto {
  clicks: number;
  impressions: number;
  avg_ctr: number;
  avg_position: number;
}

export interface SearchDailyPointDto {
  date: string;
  clicks: number;
  impressions: number;
  avg_ctr: number;
  avg_position: number;
}

export interface SearchTopPageItemDto {
  page_id: string;
  url: string;
  title: string | null;
  clicks: number;
  impressions: number;
  avg_ctr: number;
  avg_position: number;
}

export interface SearchTopQueryItemDto {
  keyword_id: string;
  query: string;
  clicks: number;
  impressions: number;
  avg_ctr: number;
  avg_position: number;
}

export interface SearchReportDto {
  tenant_id: string;
  site_id: string | null;
  date_from: string;
  date_to: string;
  totals: SearchTotalsDto;
  daily_series: SearchDailyPointDto[];
  top_pages: SearchTopPageItemDto[];
  top_queries: SearchTopQueryItemDto[];
}
