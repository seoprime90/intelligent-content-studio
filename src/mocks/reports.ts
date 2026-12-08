/**
 * DEMO DATA ONLY. Used exclusively when `isDemoModeAllowed()` is true.
 */
import type { AiCostsReportDto, ProductionReportDto, SearchReportDto } from "@/types/reports";

export const DEMO_PRODUCTION_REPORT: ProductionReportDto = {
  tenant_id: "demo-tenant",
  site_id: null,
  date_from: "2026-11-01",
  date_to: "2026-11-30",
  throughput_series: [
    { date: "2026-11-05", briefs_created: 4, articles_generated: 3, wp_drafts_synced: 2 },
    { date: "2026-11-10", briefs_created: 6, articles_generated: 5, wp_drafts_synced: 4 },
    { date: "2026-11-15", briefs_created: 5, articles_generated: 4, wp_drafts_synced: 3 },
    { date: "2026-11-20", briefs_created: 8, articles_generated: 6, wp_drafts_synced: 5 },
    { date: "2026-11-25", briefs_created: 7, articles_generated: 7, wp_drafts_synced: 6 },
  ],
  wp_delivery_summary: {
    synced: 20,
    pending: 4,
    failed: 1,
    requires_attention: 2,
  },
};

export const DEMO_SEARCH_REPORT: SearchReportDto = {
  tenant_id: "demo-tenant",
  site_id: null,
  date_from: "2026-11-01",
  date_to: "2026-11-30",
  totals: {
    clicks: 4820,
    impressions: 96400,
    avg_ctr: 0.05,
    avg_position: 11.4,
  },
  daily_series: [
    { date: "2026-11-05", clicks: 820, impressions: 17100, avg_ctr: 0.048, avg_position: 12.1 },
    { date: "2026-11-10", clicks: 940, impressions: 18500, avg_ctr: 0.051, avg_position: 11.8 },
    { date: "2026-11-15", clicks: 990, impressions: 19200, avg_ctr: 0.052, avg_position: 11.3 },
    { date: "2026-11-20", clicks: 1010, impressions: 20100, avg_ctr: 0.05, avg_position: 11.0 },
    { date: "2026-11-25", clicks: 1060, impressions: 21500, avg_ctr: 0.049, avg_position: 10.8 },
  ],
  top_pages: [
    {
      page_id: "pg-1",
      url: "https://example.ir/blog/student-laptop-guide",
      title: "راهنمای خرید لپ‌تاپ دانشجویی",
      clicks: 1420,
      impressions: 24500,
      avg_ctr: 0.058,
      avg_position: 6.2,
    },
    {
      page_id: "pg-2",
      url: "https://example.ir/blog/protein-supplement",
      title: "مقایسه مکمل پروتئین وی",
      clicks: 980,
      impressions: 19800,
      avg_ctr: 0.049,
      avg_position: 8.7,
    },
  ],
  top_queries: [
    {
      keyword_id: "kw-1",
      query: "لپ تاپ دانشجویی ارزان",
      clicks: 640,
      impressions: 11200,
      avg_ctr: 0.057,
      avg_position: 5.4,
    },
    {
      keyword_id: "kw-2",
      query: "بهترین پروتئین وی",
      clicks: 510,
      impressions: 9800,
      avg_ctr: 0.052,
      avg_position: 7.9,
    },
  ],
};

export const DEMO_AI_COSTS_REPORT: AiCostsReportDto = {
  tenant_id: "demo-tenant",
  date_from: "2026-11-01",
  date_to: "2026-11-30",
  total_requests: 148,
  total_tokens: 412500,
  total_cost_usd: 14.85,
  ai_cost_by_capability: [
    {
      capability: "article_generation",
      request_count: 62,
      total_tokens: 268000,
      total_cost_usd: 9.4,
    },
    { capability: "brief_synthesis", request_count: 48, total_tokens: 96000, total_cost_usd: 3.25 },
    { capability: "seo_enrichment", request_count: 38, total_tokens: 48500, total_cost_usd: 2.2 },
  ],
  ai_cost_by_provider: [
    {
      provider_name: "9Router",
      request_count: 112,
      total_tokens: 320000,
      total_cost_usd: 11.2,
      error_rate: 0.018,
      fallback_rate: 0.009,
    },
    {
      provider_name: "OpenAI",
      request_count: 36,
      total_tokens: 92500,
      total_cost_usd: 3.65,
      error_rate: 0,
      fallback_rate: 0,
    },
  ],
};
