import type {
  AiCostsReportDto,
  ProductionReportDto,
  ReportExportType,
  SearchReportDto,
} from "@/types/reports";

export type CsvCellValue = string | number | boolean | null | undefined;

const FORMULA_PREFIX_RE = /^[=+\-@]/;
const NEEDS_QUOTING_RE = /[",\r\n]/;

function firstNonWhitespaceOrControlChar(value: string): string | null {
  for (let i = 0; i < value.length; i += 1) {
    const ch = value[i];
    if (!ch) continue;
    const code = ch.charCodeAt(0);
    if (code <= 0x20 || (code >= 0x7f && code <= 0x9f) || /\s/.test(ch)) {
      continue;
    }
    return ch;
  }
  return null;
}

/**
 * Neutralizes spreadsheet formula injection on untrusted text cells while
 * preserving typed numeric values (including negative numbers).
 */
export function neutralizeCsvText(value: string): string {
  if (value.length === 0) {
    return "";
  }
  const firstChar = value[0];
  if (firstChar === "\t" || firstChar === "\r" || firstChar === "\n") {
    return `'${value}`;
  }
  const firstMeaningful = firstNonWhitespaceOrControlChar(value);
  if (firstMeaningful !== null && FORMULA_PREFIX_RE.test(firstMeaningful)) {
    return `'${value}`;
  }
  return value;
}

/**
 * Formats and RFC-4180 escapes a single CSV cell.
 */
export function formatCsvCell(value: CsvCellValue): string {
  if (value === null || value === undefined) {
    return "";
  }
  if (typeof value === "number") {
    return Number.isFinite(value) ? String(value) : "";
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  const safe = neutralizeCsvText(value);
  if (NEEDS_QUOTING_RE.test(safe)) {
    return `"${safe.replace(/"/g, '""')}"`;
  }
  return safe;
}

/**
 * Serializes an array of rows into a UTF-8 BOM prefixed RFC-4180 CSV string.
 */
export function serializeCsvRows(rows: CsvCellValue[][]): string {
  const body = rows.map((row) => row.map(formatCsvCell).join(",")).join("\r\n");
  return `\uFEFF${body}`;
}

export function serializeProductionReportCsv(report: ProductionReportDto): string {
  const rows: CsvCellValue[][] = [
    ["section", "date", "briefs_created", "articles_generated", "wp_drafts_synced"],
    ...report.throughput_series.map((point) => [
      "throughput",
      point.date,
      point.briefs_created,
      point.articles_generated,
      point.wp_drafts_synced,
    ]),
    ["section", "metric", "value"],
    ["wp_delivery_summary", "synced", report.wp_delivery_summary.synced],
    ["wp_delivery_summary", "pending", report.wp_delivery_summary.pending],
    ["wp_delivery_summary", "failed", report.wp_delivery_summary.failed],
    ["wp_delivery_summary", "requires_attention", report.wp_delivery_summary.requires_attention],
  ];
  return serializeCsvRows(rows);
}

export function serializeSearchReportCsv(report: SearchReportDto): string {
  const rows: CsvCellValue[][] = [
    ["section", "date", "clicks", "impressions", "avg_ctr", "avg_position"],
    ...report.daily_series.map((point) => [
      "daily_series",
      point.date,
      point.clicks,
      point.impressions,
      point.avg_ctr,
      point.avg_position,
    ]),
    ["section", "keyword_id", "query", "clicks", "impressions", "avg_ctr", "avg_position"],
    ...report.top_queries.map((item) => [
      "top_queries",
      item.keyword_id,
      item.query,
      item.clicks,
      item.impressions,
      item.avg_ctr,
      item.avg_position,
    ]),
    ["section", "page_id", "url", "title", "clicks", "impressions", "avg_ctr", "avg_position"],
    ...report.top_pages.map((item) => [
      "top_pages",
      item.page_id,
      item.url,
      item.title ?? "",
      item.clicks,
      item.impressions,
      item.avg_ctr,
      item.avg_position,
    ]),
  ];
  return serializeCsvRows(rows);
}

export function serializeAiCostsReportCsv(report: AiCostsReportDto): string {
  const rows: CsvCellValue[][] = [
    ["section", "capability", "request_count", "total_tokens", "total_cost_usd"],
    ...report.ai_cost_by_capability.map((item) => [
      "ai_cost_by_capability",
      item.capability,
      item.request_count,
      item.total_tokens,
      item.total_cost_usd,
    ]),
    [
      "section",
      "provider_name",
      "request_count",
      "total_tokens",
      "total_cost_usd",
      "error_rate",
      "fallback_rate",
    ],
    ...report.ai_cost_by_provider.map((item) => [
      "ai_cost_by_provider",
      item.provider_name,
      item.request_count,
      item.total_tokens,
      item.total_cost_usd,
      item.error_rate,
      item.fallback_rate,
    ]),
  ];
  return serializeCsvRows(rows);
}

export function serializeDemoReportCsv(
  tab: ReportExportType,
  reports: {
    production: ProductionReportDto;
    search: SearchReportDto;
    ai_cost: AiCostsReportDto;
  },
): string {
  if (tab === "production") {
    return serializeProductionReportCsv(reports.production);
  }
  if (tab === "search") {
    return serializeSearchReportCsv(reports.search);
  }
  return serializeAiCostsReportCsv(reports.ai_cost);
}
