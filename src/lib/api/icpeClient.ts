/**
 * Typed HTTP client for the external Python FastAPI backend (ICPE API).
 * Holds zero secrets; credentials entered in configuration forms are sent over
 * HTTPS/HTTP directly to FastAPI and never cached in browser state.
 */
import { broadcastAuthEvent, subscribeAuthEvents, withAuthLock } from "@/lib/auth/authCoordinator";
import type {
  AnalysisResultRecord,
  ClusterHistoryEntry,
  ClusterStatus,
  ContentItem,
  DomainEventRecord,
  IntegrationIndicator,
  IntentClassification,
  KeywordAssociation,
  KeywordRecord,
  KeywordRole,
  KeywordStatus,
  MappingReviewStatus,
  PageKeywordMapping,
  RecommendationRecord,
  ReviewState,
  SearchIntent,
  Site,
  SiteIntegration,
  SiteTrendPoint,
  SyncJobRecord,
  TopicCluster,
  WpStatus,
} from "@/types/domain";
import type {
  AiCostsReportDto,
  OverviewReportDto,
  ProductionReportDto,
  ReportExportFormat,
  ReportExportType,
  SearchReportDto,
} from "@/types/reports";
import type {
  TenantInvitationCreateRequestDto,
  TenantInvitationCreateResponseDto,
  TenantInvitationDto,
  TenantMemberDto,
  TenantMemberStatus,
  TenantMemberUpdateRequestDto,
  TenantSettingsDto,
  TenantSettingsUpdateRequestDto,
} from "@/types/settings";
import type {
  WorkflowApprovalDecisionRequestDto,
  WorkflowApprovalRequestDto,
  WorkflowDefinitionDto,
  WorkflowEventDto,
  WorkflowRunControlRequestDto,
  WorkflowRunDto,
  WorkflowRunRecoverRequestDto,
  WorkflowRunStartRequestDto,
  WorkflowRunStatus,
} from "@/types/workflows";

export const API_BASE_URL =
  (typeof import.meta !== "undefined" &&
    (import.meta as unknown as { env?: Record<string, string> }).env?.["VITE_ICPE_API_URL"]) ||
  "/api/v1";

export const CSRF_COOKIE_NAME = "icpe_csrf";
export const CSRF_HEADER_NAME = "X-CSRF-Token";

export interface ValidationErrorDetail {
  loc?: Array<string | number>;
  msg?: string;
  type?: string;
}

export class IcpeApiError extends Error {
  status: number;
  code?: string | undefined;
  validationErrors?: ValidationErrorDetail[] | undefined;

  constructor(
    status: number,
    message: string,
    options?: {
      code?: string | undefined;
      validationErrors?: ValidationErrorDetail[] | undefined;
    },
  ) {
    super(message);
    this.name = "IcpeApiError";
    this.status = status;
    this.code = options?.code;
    this.validationErrors = options?.validationErrors;
  }
}

/* ---------- In-memory Bearer token & coordinated refresh ---------- */
let inMemoryAccessToken: string | null = null;
let lastTokenExpiresInSeconds: number | null = null;
let refreshInFlight: Promise<string | null> | null = null;
let externalRefreshHandler: (() => Promise<string | null>) | null = null;

export function getAccessToken(): string | null {
  return inMemoryAccessToken;
}

export function getLastTokenExpiresIn(): number | null {
  return lastTokenExpiresInSeconds;
}

export function setAccessToken(token: string | null, expiresInSeconds?: number): void {
  inMemoryAccessToken = token;
  if (token === null) {
    lastTokenExpiresInSeconds = null;
  } else if (typeof expiresInSeconds === "number" && expiresInSeconds > 0) {
    lastTokenExpiresInSeconds = expiresInSeconds;
  }
}

export function clearAccessToken(): void {
  inMemoryAccessToken = null;
  lastTokenExpiresInSeconds = null;
}

export function setRefreshHandler(handler: (() => Promise<string | null>) | null): void {
  externalRefreshHandler = handler;
}

subscribeAuthEvents((event) => {
  if (event.type === "AUTH_LOGOUT") {
    clearAccessToken();
  }
});

export function readCsrfToken(): string | null {
  if (typeof document === "undefined" || !document.cookie) {
    return null;
  }
  const prefix = `${CSRF_COOKIE_NAME}=`;
  for (const rawPart of document.cookie.split(";")) {
    const part = rawPart.trim();
    if (part.startsWith(prefix)) {
      const value = part.slice(prefix.length);
      try {
        return decodeURIComponent(value);
      } catch {
        return value;
      }
    }
  }
  return null;
}

const STATE_CHANGING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const NO_RETRY_PATHS = new Set(["/auth/login", "/auth/refresh", "/auth/invitations/accept"]);

function normalizeErrorDetail(
  status: number,
  body: unknown,
): {
  message: string;
  code?: string | undefined;
  validationErrors?: ValidationErrorDetail[] | undefined;
} {
  if (!body || typeof body !== "object") {
    return { message: `HTTP ${status}` };
  }
  const record = body as { detail?: unknown; code?: unknown };
  const code = typeof record.code === "string" ? record.code : undefined;

  if (typeof record.detail === "string" && record.detail.trim()) {
    return { message: record.detail, code };
  }
  if (Array.isArray(record.detail)) {
    const items = record.detail.filter((item): item is ValidationErrorDetail =>
      Boolean(item && typeof item === "object"),
    );
    const messages = items
      .map((item) => {
        const msg = typeof item.msg === "string" ? item.msg.trim() : "";
        if (!msg) return "";
        if (Array.isArray(item.loc) && item.loc.length > 0) {
          const field = item.loc.filter((part) => part !== "body").join(".");
          return field ? `${field}: ${msg}` : msg;
        }
        return msg;
      })
      .filter(Boolean);
    return {
      message: messages.length > 0 ? messages.join("؛ ") : `HTTP ${status}`,
      code,
      validationErrors: items,
    };
  }
  return { message: `HTTP ${status}`, code };
}

async function performRawRefresh(): Promise<string | null> {
  const csrf = readCsrfToken();
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (csrf) {
    headers[CSRF_HEADER_NAME] = csrf;
  }

  const res = await fetch(`${API_BASE_URL}/auth/refresh`, {
    method: "POST",
    credentials: "include",
    headers,
  });

  if (!res.ok) {
    if (res.status === 401 || res.status === 403) {
      clearAccessToken();
      broadcastAuthEvent({ type: "AUTH_LOGOUT", reason: "session_expired" });
    }
    return null;
  }

  const data = (await res.json()) as RefreshResponseDto;
  setAccessToken(data.access_token, data.expires_in);
  broadcastAuthEvent({ type: "AUTH_REFRESHED" });
  return data.access_token;
}

export async function refreshAccessTokenCoordinated(): Promise<string | null> {
  if (refreshInFlight) {
    return refreshInFlight;
  }
  const runner = externalRefreshHandler ?? performRawRefresh;
  refreshInFlight = withAuthLock(() => runner())
    .then((token) => {
      if (token) {
        setAccessToken(token);
      }
      return token;
    })
    .finally(() => {
      refreshInFlight = null;
    });
  return refreshInFlight;
}

interface RequestOptions extends RequestInit {
  retryOn401?: boolean;
  skipAuth?: boolean;
}

async function request<T>(path: string, init?: RequestOptions): Promise<T> {
  const { retryOn401 = true, skipAuth = false, ...fetchInit } = init ?? {};
  const method = (fetchInit.method ?? "GET").toUpperCase();
  const headers = new Headers(fetchInit.headers);

  if (!headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (!skipAuth && inMemoryAccessToken && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${inMemoryAccessToken}`);
  }
  if (STATE_CHANGING_METHODS.has(method) && !headers.has(CSRF_HEADER_NAME)) {
    const csrf = readCsrfToken();
    if (csrf) {
      headers.set(CSRF_HEADER_NAME, csrf);
    }
  }

  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...fetchInit,
    method,
    credentials: "include",
    headers,
  });

  if (res.status === 401 && retryOn401 && !skipAuth && !NO_RETRY_PATHS.has(path)) {
    const refreshedToken = await refreshAccessTokenCoordinated();
    if (refreshedToken) {
      return request<T>(path, { ...init, retryOn401: false });
    }
  }

  if (!res.ok) {
    let parsed: unknown;
    try {
      parsed = await res.json();
    } catch {
      // ignore non-json error body
    }
    const normalized = normalizeErrorDetail(res.status, parsed);
    throw new IcpeApiError(res.status, normalized.message, {
      code: normalized.code,
      validationErrors: normalized.validationErrors,
    });
  }

  if (res.status === 204 || res.headers.get("content-length") === "0") {
    return undefined as T;
  }

  const text = await res.text();
  if (!text) {
    return undefined as T;
  }
  return JSON.parse(text) as T;
}

export interface ReportExportDownload {
  blob: Blob;
  filename: string;
  contentType: string;
}

function buildQuery(params?: Record<string, string | number | boolean | null | undefined>): string {
  if (!params) return "";
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      qs.set(key, String(value));
    }
  }
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

function extractDownloadFilename(disposition: string | null, fallback: string): string {
  if (!disposition) return fallback;
  const utf8Match = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1].trim().replace(/^"|"$/g, ""));
    } catch {
      return utf8Match[1].trim().replace(/^"|"$/g, "");
    }
  }
  const plainMatch = /filename="?([^";]+)"?/i.exec(disposition);
  if (plainMatch?.[1]) {
    return plainMatch[1].trim();
  }
  return fallback;
}

async function requestBlob(
  path: string,
  fallbackFilename: string,
  init?: RequestOptions,
): Promise<ReportExportDownload> {
  const { retryOn401 = true, skipAuth = false, ...fetchInit } = init ?? {};
  const method = (fetchInit.method ?? "GET").toUpperCase();
  const headers = new Headers(fetchInit.headers);

  if (!skipAuth && inMemoryAccessToken && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${inMemoryAccessToken}`);
  }
  if (STATE_CHANGING_METHODS.has(method) && !headers.has(CSRF_HEADER_NAME)) {
    const csrf = readCsrfToken();
    if (csrf) {
      headers.set(CSRF_HEADER_NAME, csrf);
    }
  }

  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...fetchInit,
    method,
    credentials: "include",
    headers,
  });

  if (res.status === 401 && retryOn401 && !skipAuth && !NO_RETRY_PATHS.has(path)) {
    const refreshedToken = await refreshAccessTokenCoordinated();
    if (refreshedToken) {
      return requestBlob(path, fallbackFilename, { ...init, retryOn401: false });
    }
  }

  if (!res.ok) {
    let parsed: unknown;
    try {
      parsed = await res.json();
    } catch {
      // ignore non-json error body
    }
    const normalized = normalizeErrorDetail(res.status, parsed);
    throw new IcpeApiError(res.status, normalized.message, {
      code: normalized.code,
      validationErrors: normalized.validationErrors,
    });
  }

  const blob = await res.blob();
  const contentType = res.headers.get("content-type") ?? blob.type ?? "application/octet-stream";
  const filename = extractDownloadFilename(
    res.headers.get("content-disposition"),
    fallbackFilename,
  );
  return { blob, filename, contentType };
}

interface MultipartUploadOptions {
  onProgress?: ((percent: number) => void) | undefined;
  retryOn401?: boolean | undefined;
}

function uploadMultipartWithProgress<T>(
  path: string,
  formData: FormData,
  options: MultipartUploadOptions = {},
): Promise<T> {
  const { onProgress, retryOn401 = true } = options;

  return new Promise<T>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE_URL}${path}`, true);
    xhr.withCredentials = true;

    if (inMemoryAccessToken) {
      xhr.setRequestHeader("Authorization", `Bearer ${inMemoryAccessToken}`);
    }
    const csrf = readCsrfToken();
    if (csrf) {
      xhr.setRequestHeader(CSRF_HEADER_NAME, csrf);
    }

    if (onProgress && xhr.upload) {
      xhr.upload.onprogress = (event: ProgressEvent<EventTarget>) => {
        if (event.lengthComputable && event.total > 0) {
          onProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)));
        }
      };
    }

    xhr.onload = () => {
      if (xhr.status === 401 && retryOn401 && !NO_RETRY_PATHS.has(path)) {
        void refreshAccessTokenCoordinated().then((refreshed) => {
          if (!refreshed) {
            let parsed401: unknown;
            try {
              parsed401 = xhr.responseText ? JSON.parse(xhr.responseText) : undefined;
            } catch {
              // ignore non-json
            }
            const normalized = normalizeErrorDetail(401, parsed401);
            reject(
              new IcpeApiError(401, normalized.message, {
                code: normalized.code,
                validationErrors: normalized.validationErrors,
              }),
            );
            return;
          }
          uploadMultipartWithProgress<T>(path, formData, {
            onProgress,
            retryOn401: false,
          }).then(resolve, reject);
        }, reject);
        return;
      }

      let parsed: unknown;
      try {
        parsed = xhr.responseText ? JSON.parse(xhr.responseText) : undefined;
      } catch {
        // ignore non-json
      }

      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(100);
        resolve(parsed as T);
        return;
      }

      const normalized = normalizeErrorDetail(xhr.status, parsed);
      reject(
        new IcpeApiError(xhr.status, normalized.message, {
          code: normalized.code,
          validationErrors: normalized.validationErrors,
        }),
      );
    };

    xhr.onerror = () => {
      reject(new IcpeApiError(0, "خطای شبکه در ارتباط با سرور بارگذاری."));
    };

    xhr.ontimeout = () => {
      reject(new IcpeApiError(0, "زمان پاسخ‌گویی سرور بارگذاری به پایان رسید."));
    };

    xhr.send(formData);
  });
}

/* ---------- Raw API DTO shapes ---------- */
interface RawSiteIntegration {
  id: string;
  site_id: string;
  tenant_id: string;
  provider: SiteIntegration;
  status: "not_connected" | "connected" | "error";
  config_summary: Record<string, unknown>;
  has_credentials: boolean;
  last_checked_at: string | null;
  last_error: string | null;
}

interface RawSite {
  site_id: string;
  tenant_id: string;
  name: string;
  domain: string;
  base_url: string;
  cms_type: string;
  language: string;
  status: "active" | "inactive";
  last_sync_at: string | null;
  integrations: RawSiteIntegration[];
}

interface RawContentPage {
  id: string;
  site_id: string;
  tenant_id: string;
  external_id: string;
  content_type: "post" | "page";
  wp_status: WpStatus;
  url: string;
  canonical_url: string | null;
  slug: string;
  title: string;
  meta_description: string | null;
  categories: string[];
  modified_at: string | null;
  focus_keyword: string | null;
  gsc_clicks: number | null;
  primary_keyword_id: string | null;
  last_synced_at: string;
}

interface RawPageKeywordLink {
  id: string;
  page_id: string;
  page_title: string;
  page_url: string;
  keyword_id: string;
  keyword: string;
  role: KeywordRole;
  source: string;
  confidence: number;
  review_status: MappingReviewStatus;
  reviewed_by: string | null;
  reviewed_at: string | null;
}

interface RawKeyword {
  id: string;
  site_id: string;
  tenant_id: string;
  keyword: string;
  normalized_keyword?: string;
  source_name?: string;
  status: KeywordStatus;
  cluster_id: string | null;
  cluster_name?: string | null;
  intent: SearchIntent | null;
  opportunity_score: number;
  opportunity_breakdown?: Record<string, number>;
  gsc: {
    clicks: number;
    impressions: number;
    ctr: number;
    position: number;
    period_start?: string | null;
    period_end?: string | null;
  } | null;
  search_volume: { value: number; source: string } | null;
  mappings: RawPageKeywordLink[];
}

interface RawKeywordMetricPoint {
  metric_date: string;
  period_start: string;
  period_end: string;
  page_id: string | null;
  clicks: number;
  impressions: number;
  ctr: number;
  avg_position: number;
  source: string;
}

interface RawIntent {
  id: string;
  site_id: string;
  tenant_id: string;
  target_type: "keyword" | "content";
  target_id: string;
  suggested: SearchIntent;
  confidence: number;
  explanation: string;
  evidence: string[];
  review: ReviewState;
  final_intent: SearchIntent;
  override_note: string | null;
}

interface RawClusterWorkspace {
  version: number;
  clusters: {
    id: string;
    site_id: string;
    tenant_id: string;
    name: string;
    primary_topic: string;
    keyword_ids: string[];
    confidence: number;
    status: ClusterStatus;
  }[];
  history: {
    version: number;
    site_id: string;
    tenant_id: string;
    action: ClusterHistoryEntry["action"];
    summary: string;
    at: string;
  }[];
}

interface RawSyncJob {
  id: string;
  site_id: string;
  tenant_id: string;
  job_type: string;
  status: string;
  period_start: string | null;
  period_end: string | null;
  triggered_by: string;
  items_discovered: number;
  items_upserted: number;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  history: {
    id: string;
    provider: string;
    action: string;
    status: string;
    records_read: number;
    records_written: number;
    details: Record<string, unknown>;
    recorded_at: string;
  }[];
}

interface RawAnalysisResult {
  id: string;
  site_id: string;
  tenant_id: string;
  analysis_type: string;
  subject_type: string;
  subject_id: string;
  severity: string;
  score: number;
  title: string;
  summary: string;
  evidence: Record<string, unknown>;
  source_basis: string;
  created_at: string;
}

interface RawRecommendation {
  id: string;
  site_id: string;
  tenant_id: string;
  rec_type: string;
  target_keyword_id: string | null;
  target_page_id: string | null;
  title: string;
  rationale: string;
  suggested_action: Record<string, unknown>;
  origin: string;
  confidence: number;
  approval_status: string;
  approved_by: string | null;
  approved_at: string | null;
  decision_note: string | null;
  created_at: string;
}

interface RawDomainEvent {
  id: string;
  site_id: string | null;
  tenant_id: string;
  event_type: string;
  aggregate_type: string;
  aggregate_id: string;
  payload: Record<string, unknown>;
  actor: string;
  occurred_at: string;
}

function mapIndicator(st?: string): IntegrationIndicator {
  if (st === "connected") return "demo_connected";
  if (st === "unavailable") return "unavailable";
  if (st === "error") return "error";
  return "not_connected";
}

function mapSite(r: RawSite): Site {
  const byProv = Object.fromEntries(r.integrations.map((i) => [i.provider, i.status]));
  return {
    siteId: r.site_id,
    tenantId: r.tenant_id,
    name: r.name,
    domain: r.domain,
    status: r.status,
    connections: {
      wordpress: mapIndicator(byProv["wordpress"]),
      rankmath: mapIndicator(byProv["rankmath"]),
      gsc: mapIndicator(byProv["gsc"]),
    },
    lastSyncAt: r.last_sync_at,
  };
}

function mapSyncJob(j: RawSyncJob): SyncJobRecord {
  return {
    id: j.id,
    siteId: j.site_id,
    tenantId: j.tenant_id,
    jobType: j.job_type,
    status: j.status,
    periodStart: j.period_start,
    periodEnd: j.period_end,
    triggeredBy: j.triggered_by,
    itemsDiscovered: j.items_discovered,
    itemsUpserted: j.items_upserted,
    errorMessage: j.error_message,
    startedAt: j.started_at,
    finishedAt: j.finished_at,
    createdAt: j.created_at,
    history: j.history.map((h) => ({
      id: h.id,
      provider: h.provider,
      action: h.action,
      status: h.status,
      recordsRead: h.records_read,
      recordsWritten: h.records_written,
      details: h.details,
      recordedAt: h.recorded_at,
    })),
  };
}

function mapRecommendation(r: RawRecommendation): RecommendationRecord {
  return {
    id: r.id,
    siteId: r.site_id,
    tenantId: r.tenant_id,
    recType: r.rec_type,
    targetKeywordId: r.target_keyword_id,
    targetPageId: r.target_page_id,
    title: r.title,
    rationale: r.rationale,
    suggestedAction: r.suggested_action,
    origin: r.origin,
    confidence: r.confidence,
    approvalStatus: r.approval_status,
    approvedBy: r.approved_by,
    approvedAt: r.approved_at,
    decisionNote: r.decision_note,
    createdAt: r.created_at,
  };
}

export interface AiCapabilityDto {
  id: string;
  name: string;
  description: string;
  input_formats: string[];
  output_formats: string[];
}

export interface AiModelDto {
  id: string;
  provider_id: string;
  model_key: string;
  display_name: string;
  capabilities: string[];
  context_window: number | null;
  input_cost_per_1m: number | null;
  output_cost_per_1m: number | null;
  avg_latency_ms: number | null;
  quality_tier: number;
  is_enabled: boolean;
}

export interface AiDiscoveredModelDto {
  id: string;
  owned_by?: string | null;
  already_registered: boolean;
}

export interface AiProviderDiscoveryDto {
  ok: boolean;
  status: string;
  message: string;
  latency_ms: number;
  models: AiDiscoveredModelDto[];
}

export interface AiDefaultModelAssignDto {
  provider_id: string;
  model_id: string;
  model_key: string;
  updated_profile_keys: string[];
  skipped_profile_keys: string[];
}

export interface AiTaskRoutingTestDto {
  ok: boolean;
  status: string;
  message: string;
  latency_ms: number;
  task_key: string;
  required_capability: string;
  resolved_provider_id: string | null;
  resolved_provider_name: string | null;
  resolved_model_id: string | null;
  resolved_model_key: string | null;
  used_fallback: boolean;
  candidates: Array<{
    provider_id: string;
    provider_name: string;
    model_id: string | null;
    model_key: string | null;
    priority: number;
    is_fallback: boolean;
  }>;
}

export interface AiProviderDto {
  id: string;
  tenant_id: string;
  vendor: string;
  name: string;
  adapter_type: string;
  base_url: string;
  is_enabled: boolean;
  health_status: string;
  failure_count: number;
  has_credentials: boolean;
  last_checked_at: string | null;
  last_error: string | null;
  capabilities: string[];
  models: AiModelDto[];
}

export interface AiTaskProfileDto {
  id: string;
  tenant_id: string;
  task_key: string;
  name: string;
  required_capability: string;
  routing_preference: "quality_first" | "cost_first" | "latency_first" | "balanced";
  confidence_threshold: number;
  max_budget_usd_daily: number | null;
  timeout_seconds: number;
  max_retries: number;
  routing_rules: {
    id: string;
    provider_id: string;
    model_id: string | null;
    priority: number;
    is_default: boolean;
    is_enabled: boolean;
  }[];
  fallback_rules: {
    id: string;
    from_provider_id: string | null;
    fallback_provider_id: string;
    fallback_model_id: string | null;
    priority: number;
    is_enabled: boolean;
  }[];
}

export interface AiUsageSummaryDto {
  days: number;
  total_requests: number;
  total_input_tokens: number;
  total_output_tokens: number;
  measured_cost_usd: number;
  estimated_cost_usd: number;
  by_provider: {
    provider_name: string;
    requests: number;
    input_tokens: number;
    output_tokens: number;
    measured_cost_usd: number;
    estimated_cost_usd: number;
    avg_latency_ms: number;
  }[];
}

export interface AiRequestLogDto {
  id: string;
  correlation_id: string;
  task_key: string;
  capability: string;
  provider_name: string;
  model_key: string;
  attempt_number: number;
  is_fallback: boolean;
  latency_ms: number;
  status: string;
  error_code: string | null;
  error_message: string | null;
  response_meta: Record<string, unknown>;
  created_at: string;
}

export interface AiAuditLogDto {
  id: string;
  event_type: string;
  aggregate_type: string;
  aggregate_id: string;
  actor: string;
  payload: Record<string, unknown>;
  occurred_at: string;
}

export interface KeywordWorkspaceItem extends KeywordRecord {
  normalizedKeyword?: string | undefined;
  sourceName?: string | undefined;
  clusterName: string | null;
  intent: SearchIntent | null;
  opportunityBreakdown: Record<string, number>;
  mappings: PageKeywordMapping[];
  gscPeriodStart?: string | null;
  gscPeriodEnd?: string | null;
}

export interface KeywordListQuery {
  search?: string | undefined;
  status?: KeywordStatus | undefined;
  clusterId?: string | undefined;
  intent?: SearchIntent | undefined;
  association?: KeywordAssociation | undefined;
  positionBand?: "1-3" | "4-10" | "11-20" | "20+" | undefined;
  sortBy?: "keyword" | "clicks" | "impressions" | "ctr" | "position" | "score" | undefined;
  sortDir?: "asc" | "desc" | undefined;
  page?: number | undefined;
  pageSize?: number | undefined;
}

export interface PaginatedKeywordsResponse {
  items: KeywordWorkspaceItem[];
  total: number;
  page: number;
  pageSize: number;
}

export interface KeywordMetricPoint {
  metricDate: string;
  periodStart: string;
  periodEnd: string;
  pageId: string | null;
  clicks: number;
  impressions: number;
  ctr: number;
  avgPosition: number;
  source: string;
}

function mapPageKeywordLink(
  m: RawPageKeywordLink,
  siteId: string,
  tenantId = "",
): PageKeywordMapping {
  return {
    id: m.id,
    siteId,
    tenantId,
    pageId: m.page_id,
    pageTitle: m.page_title,
    pageUrl: m.page_url,
    keywordId: m.keyword_id,
    keyword: m.keyword,
    role: m.role,
    source: m.source,
    confidence: m.confidence,
    reviewStatus: m.review_status,
    reviewedBy: m.reviewed_by,
    reviewedAt: m.reviewed_at,
  };
}

function mapKeywordItem(k: RawKeyword): KeywordWorkspaceItem {
  const primary = k.mappings.find((m) => m.role === "primary" && m.review_status !== "rejected");
  const anyLink = primary ?? k.mappings[0] ?? null;
  const association: KeywordAssociation = primary
    ? "primary"
    : anyLink
      ? "secondary"
      : "unassigned";
  return {
    id: k.id,
    siteId: k.site_id,
    tenantId: k.tenant_id,
    keyword: k.keyword,
    normalizedKeyword: k.normalized_keyword,
    sourceName: k.source_name,
    association,
    contentId: anyLink?.page_id ?? null,
    clusterId: k.cluster_id,
    clusterName: k.cluster_name ?? null,
    intent: k.intent,
    gsc: k.gsc
      ? {
          clicks: k.gsc.clicks,
          impressions: k.gsc.impressions,
          ctr: k.gsc.ctr,
          position: k.gsc.position,
        }
      : null,
    gscPeriodStart: k.gsc?.period_start ?? null,
    gscPeriodEnd: k.gsc?.period_end ?? null,
    opportunityScore: Math.round(k.opportunity_score),
    opportunityBreakdown: k.opportunity_breakdown ?? {},
    status: k.status,
    searchVolume: k.search_volume,
    mappings: k.mappings.map((m) => mapPageKeywordLink(m, k.site_id, k.tenant_id)),
  };
}

export const icpeClient = {
  async health() {
    return request<{
      status: string;
      database: string;
      redis: string;
      nine_router_configured: boolean;
    }>("/health");
  },

  async listSites(): Promise<Site[]> {
    const rows = await request<RawSite[]>("/sites");
    return rows.map(mapSite);
  },

  async createSite(input: { name: string; domain: string; baseUrl?: string }): Promise<Site> {
    const row = await request<RawSite>("/sites", {
      method: "POST",
      body: JSON.stringify({
        name: input.name,
        domain: input.domain,
        base_url: input.baseUrl,
      }),
    });
    return mapSite(row);
  },

  async updateSite(
    siteId: string,
    patch: { name?: string; domain?: string; status?: "active" | "inactive" },
  ): Promise<Site> {
    const row = await request<RawSite>(`/sites/${siteId}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
    return mapSite(row);
  },

  async configureWordPress(
    siteId: string,
    body: {
      base_url?: string;
      username: string;
      app_password?: string;
      include_drafts?: boolean;
    },
  ) {
    return request<RawSiteIntegration>(`/sites/${siteId}/integrations/wordpress`, {
      method: "PUT",
      body: JSON.stringify(body),
    });
  },

  async configureGsc(
    siteId: string,
    body: {
      property_uri: string;
      service_account_json?: Record<string, unknown>;
      default_days?: number;
    },
  ) {
    return request<RawSiteIntegration>(`/sites/${siteId}/integrations/gsc`, {
      method: "PUT",
      body: JSON.stringify(body),
    });
  },

  async triggerSync(
    siteId: string,
    jobType: "wordpress_inventory" | "gsc_performance" | "full_sync" = "full_sync",
  ): Promise<SyncJobRecord> {
    const raw = await request<RawSyncJob>(`/sites/${siteId}/sync`, {
      method: "POST",
      body: JSON.stringify({ job_type: jobType }),
    });
    return mapSyncJob(raw);
  },

  async listSyncHistory(siteId: string): Promise<SyncJobRecord[]> {
    const rows = await request<RawSyncJob[]>(`/sites/${siteId}/sync/history`);
    return rows.map(mapSyncJob);
  },

  /* ---------- CP-04 WordPress Discovery, Preflight, Drafts & Rank Math Sync ---------- */
  async testWordPressConnection(siteId: string): Promise<WordPressConnectionTestResponseDto> {
    return request<WordPressConnectionTestResponseDto>(`/sites/${siteId}/wordpress/test`, {
      method: "POST",
    });
  },

  async discoverWordPressCapabilities(siteId: string): Promise<WordPressCapabilityDto> {
    return request<WordPressCapabilityDto>(`/sites/${siteId}/wordpress/discover`, {
      method: "POST",
    });
  },

  async getWordPressCapabilities(siteId: string): Promise<WordPressCapabilityDto> {
    return request<WordPressCapabilityDto>(`/sites/${siteId}/wordpress/capabilities`);
  },

  async runWordPressPreflight(projectId: string): Promise<WordPressPreflightReportDto> {
    return request<WordPressPreflightReportDto>(`/projects/${projectId}/wordpress/preflight`, {
      method: "POST",
    });
  },

  async createWordPressDraft(
    projectId: string,
    confirmDraftOnly: boolean,
  ): Promise<WordPressSyncJobDto> {
    return request<WordPressSyncJobDto>(`/projects/${projectId}/wordpress/drafts`, {
      method: "POST",
      body: JSON.stringify({ confirm_draft_only: confirmDraftOnly }),
    });
  },

  async updateWordPressDraft(
    projectId: string,
    expectedWpPostId: string,
    confirmDraftOnly: boolean,
  ): Promise<WordPressSyncJobDto> {
    return request<WordPressSyncJobDto>(`/projects/${projectId}/wordpress/drafts/update`, {
      method: "POST",
      body: JSON.stringify({
        expected_wp_post_id: expectedWpPostId,
        confirm_draft_only: confirmDraftOnly,
      }),
    });
  },

  async syncWordPressSeo(projectId: string): Promise<WordPressSyncJobDto> {
    return request<WordPressSyncJobDto>(`/projects/${projectId}/wordpress/seo-sync`, {
      method: "POST",
    });
  },

  async getWordPressMapping(projectId: string): Promise<WordPressPostMappingDto> {
    return request<WordPressPostMappingDto>(`/projects/${projectId}/wordpress/mapping`);
  },

  async listSiteWordPressJobs(siteId: string): Promise<WordPressSyncJobDto[]> {
    return request<WordPressSyncJobDto[]>(`/sites/${siteId}/wordpress/jobs`);
  },

  async getWordPressJob(jobId: string): Promise<WordPressSyncJobDto> {
    return request<WordPressSyncJobDto>(`/wordpress/jobs/${jobId}`);
  },

  async retryWordPressJob(jobId: string): Promise<WordPressSyncJobDto> {
    return request<WordPressSyncJobDto>(`/wordpress/jobs/${jobId}/retry`, {
      method: "POST",
    });
  },

  async resolveWordPressJob(
    jobId: string,
    body: {
      action: "attach_existing" | "confirm_no_remote_draft";
      wp_post_id?: string;
      note?: string;
    },
  ): Promise<WordPressSyncJobDto> {
    return request<WordPressSyncJobDto>(`/wordpress/jobs/${jobId}/resolve`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async uploadMediaAsset(params: {
    file: File;
    siteId?: string | undefined;
    title?: string | undefined;
    altText?: string | undefined;
    caption?: string | undefined;
    category?: string | undefined;
    onProgress?: ((percent: number) => void) | undefined;
  }): Promise<MediaAssetDto> {
    const formData = new FormData();
    formData.append("file", params.file);
    if (params.siteId?.trim()) formData.append("site_id", params.siteId.trim());
    if (params.title !== undefined) formData.append("title", params.title);
    if (params.altText !== undefined) formData.append("alt_text", params.altText);
    if (params.caption !== undefined) formData.append("caption", params.caption);
    if (params.category?.trim()) formData.append("category", params.category.trim());
    return uploadMultipartWithProgress<MediaAssetDto>("/media/upload", formData, {
      onProgress: params.onProgress,
    });
  },

  async listMediaAssets(
    params: {
      siteId?: string | undefined;
      category?: string | undefined;
      status?: MediaAssetStatus | undefined;
      q?: string | undefined;
      limit?: number | undefined;
      offset?: number | undefined;
    } = {},
  ): Promise<MediaAssetListResponseDto> {
    const qs = new URLSearchParams();
    if (params.siteId) qs.set("site_id", params.siteId);
    if (params.category) qs.set("category", params.category);
    if (params.status) qs.set("status", params.status);
    if (params.q) qs.set("q", params.q);
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    if (params.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<MediaAssetListResponseDto>(`/media${suffix}`);
  },

  async getMediaAsset(assetId: string): Promise<MediaAssetDto> {
    return request<MediaAssetDto>(`/media/${encodeURIComponent(assetId)}`);
  },

  async updateMediaAsset(
    assetId: string,
    body: MediaAssetUpdateRequestDto,
  ): Promise<MediaAssetDto> {
    return request<MediaAssetDto>(`/media/${encodeURIComponent(assetId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  },

  async deleteMediaAsset(assetId: string): Promise<void> {
    await request<void>(`/media/${encodeURIComponent(assetId)}`, {
      method: "DELETE",
    });
  },

  async enqueueWordPressMediaUpload(
    siteId: string,
    assetId: string,
  ): Promise<WordPressMediaSyncJobDto> {
    return request<WordPressMediaSyncJobDto>(
      `/sites/${encodeURIComponent(siteId)}/media/${encodeURIComponent(assetId)}/wordpress-upload`,
      { method: "POST" },
    );
  },

  async listSiteWordPressMediaMappings(
    siteId: string,
    syncStatus?: WordPressMediaSyncStatus,
  ): Promise<WordPressMediaMappingDto[]> {
    const qs = syncStatus ? `?sync_status=${encodeURIComponent(syncStatus)}` : "";
    return request<WordPressMediaMappingDto[]>(
      `/sites/${encodeURIComponent(siteId)}/wordpress/media-mappings${qs}`,
    );
  },

  async resolveWordPressMediaMapping(
    mappingId: string,
    body: WordPressMediaResolveRequestDto,
  ): Promise<WordPressMediaMappingDto> {
    return request<WordPressMediaMappingDto>(
      `/wordpress/media-mappings/${encodeURIComponent(mappingId)}/resolve`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    );
  },

  async getWordPressMediaJob(jobId: string): Promise<WordPressMediaSyncJobDto> {
    return request<WordPressMediaSyncJobDto>(`/wordpress/media-jobs/${encodeURIComponent(jobId)}`);
  },

  async retryWordPressMediaJob(jobId: string): Promise<WordPressMediaSyncJobDto> {
    return request<WordPressMediaSyncJobDto>(
      `/wordpress/media-jobs/${encodeURIComponent(jobId)}/retry`,
      { method: "POST" },
    );
  },

  async listInventory(siteId: string): Promise<ContentItem[]> {
    const res = await request<{ items: RawContentPage[] }>(
      `/sites/${siteId}/inventory?page=1&page_size=200`,
    );
    return res.items.map((p) => ({
      id: p.id,
      siteId: p.site_id,
      tenantId: p.tenant_id,
      title: p.title,
      slug: p.slug,
      type: p.content_type === "page" ? "page" : "post",
      wpStatus: p.wp_status,
      category: p.categories[0] ?? "عمومی",
      modifiedAt: p.modified_at ?? p.last_synced_at,
      gscClicks: p.gsc_clicks,
      primaryKeywordId: p.primary_keyword_id,
      focusKeyword: p.focus_keyword,
    }));
  },

  async listKeywordsPage(
    siteId: string,
    query: KeywordListQuery = {},
  ): Promise<PaginatedKeywordsResponse> {
    const params = new URLSearchParams();
    if (query.search?.trim()) params.set("search", query.search.trim());
    if (query.status) params.set("status", query.status);
    if (query.clusterId) params.set("cluster_id", query.clusterId);
    if (query.intent) params.set("intent", query.intent);
    if (query.association) params.set("association", query.association);
    if (query.positionBand) params.set("position_band", query.positionBand);
    if (query.sortBy) params.set("sort_by", query.sortBy);
    if (query.sortDir) params.set("sort_dir", query.sortDir);
    params.set("page", String(query.page ?? 1));
    params.set("page_size", String(query.pageSize ?? 25));

    const res = await request<{
      items: RawKeyword[];
      total: number;
      page: number;
      page_size: number;
    }>(`/sites/${siteId}/keywords?${params.toString()}`);

    return {
      items: res.items.map(mapKeywordItem),
      total: res.total,
      page: res.page,
      pageSize: res.page_size,
    };
  },

  async listKeywords(siteId: string): Promise<KeywordRecord[]> {
    const res = await this.listKeywordsPage(siteId, { page: 1, pageSize: 200 });
    return res.items;
  },

  async getKeywordMetrics(siteId: string, keywordId: string): Promise<KeywordMetricPoint[]> {
    const rows = await request<RawKeywordMetricPoint[]>(
      `/sites/${siteId}/keywords/${keywordId}/metrics`,
    );
    return rows.map((r) => ({
      metricDate: r.metric_date,
      periodStart: r.period_start,
      periodEnd: r.period_end,
      pageId: r.page_id,
      clicks: r.clicks,
      impressions: r.impressions,
      ctr: r.ctr,
      avgPosition: r.avg_position,
      source: r.source,
    }));
  },

  async updateKeywordStatus(siteId: string, keywordId: string, status: KeywordStatus) {
    return request(`/sites/${siteId}/keywords/${keywordId}/status`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    });
  },

  async listMappings(siteId: string): Promise<PageKeywordMapping[]> {
    const rows = await request<RawPageKeywordLink[]>(`/sites/${siteId}/mappings`);
    return rows.map((m) => mapPageKeywordLink(m, siteId));
  },

  async assignMapping(
    siteId: string,
    body: {
      pageId: string;
      keywordId: string;
      role: KeywordRole;
      replaceExistingPrimary?: boolean;
    },
  ) {
    return request<RawPageKeywordLink>(`/sites/${siteId}/mappings`, {
      method: "POST",
      body: JSON.stringify({
        page_id: body.pageId,
        keyword_id: body.keywordId,
        role: body.role,
        source: "manual",
        confidence: 1.0,
        review_status: "approved",
        replace_existing_primary: Boolean(body.replaceExistingPrimary),
      }),
    });
  },

  async reviewMapping(
    siteId: string,
    mappingId: string,
    reviewStatus: MappingReviewStatus,
    role?: KeywordRole,
  ) {
    return request<RawPageKeywordLink>(`/sites/${siteId}/mappings/${mappingId}/review`, {
      method: "PATCH",
      body: JSON.stringify({ review_status: reviewStatus, role }),
    });
  },

  async listIntents(siteId: string): Promise<IntentClassification[]> {
    const rows = await request<RawIntent[]>(`/sites/${siteId}/intent`);
    return rows.map((i) => ({
      id: i.id,
      siteId: i.site_id,
      tenantId: i.tenant_id,
      targetType: i.target_type,
      targetId: i.target_id,
      suggested: i.suggested,
      confidence: i.confidence,
      explanation: i.explanation,
      evidence: i.evidence,
      review: i.review,
      finalIntent: i.final_intent,
      ...(i.override_note ? { overrideNote: i.override_note } : {}),
    }));
  },

  async classifyIntents(siteId: string) {
    return request<{ classified: number }>(`/sites/${siteId}/intent/classify`, { method: "POST" });
  },

  async approveIntents(siteId: string, ids: string[]) {
    return request(`/sites/${siteId}/intent/approve`, {
      method: "POST",
      body: JSON.stringify({ ids }),
    });
  },

  async overrideIntent(siteId: string, intentId: string, intent: SearchIntent, note: string) {
    return request(`/sites/${siteId}/intent/${intentId}/override`, {
      method: "POST",
      body: JSON.stringify({ intent, note }),
    });
  },

  async resetIntent(siteId: string, intentId: string) {
    return request(`/sites/${siteId}/intent/${intentId}/reset`, { method: "POST" });
  },

  async getClusterWorkspace(siteId: string): Promise<{
    version: number;
    clusters: TopicCluster[];
    history: ClusterHistoryEntry[];
  }> {
    const raw = await request<RawClusterWorkspace>(`/sites/${siteId}/clusters`);
    return {
      version: raw.version,
      clusters: raw.clusters.map((c) => ({
        id: c.id,
        siteId: c.site_id,
        tenantId: c.tenant_id,
        name: c.name,
        primaryTopic: c.primary_topic,
        keywordIds: c.keyword_ids,
        confidence: c.confidence,
        status: c.status,
      })),
      history: raw.history.map((h) => ({
        version: h.version,
        siteId: h.site_id,
        tenantId: h.tenant_id,
        action: h.action,
        summary: h.summary,
        at: h.at,
      })),
    };
  },

  async autoCluster(siteId: string) {
    return request(`/sites/${siteId}/clusters/auto`, { method: "POST" });
  },

  async createCluster(siteId: string, name: string, primaryTopic: string) {
    return request(`/sites/${siteId}/clusters`, {
      method: "POST",
      body: JSON.stringify({ name, primary_topic: primaryTopic }),
    });
  },

  async editCluster(siteId: string, clusterId: string, name: string, primaryTopic: string) {
    return request(`/sites/${siteId}/clusters/${clusterId}`, {
      method: "PATCH",
      body: JSON.stringify({ name, primary_topic: primaryTopic }),
    });
  },

  async updateClusterStatus(siteId: string, clusterId: string, status: ClusterStatus) {
    return request(`/sites/${siteId}/clusters/${clusterId}/status`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    });
  },

  async moveClusterKeyword(siteId: string, keywordId: string, toClusterId: string) {
    return request(`/sites/${siteId}/clusters/move`, {
      method: "POST",
      body: JSON.stringify({ keyword_id: keywordId, to_cluster_id: toClusterId }),
    });
  },

  async mergeClusters(siteId: string, clusterIds: string[], name: string) {
    return request(`/sites/${siteId}/clusters/merge`, {
      method: "POST",
      body: JSON.stringify({ cluster_ids: clusterIds, name }),
    });
  },

  async splitCluster(siteId: string, clusterId: string, keywordIds: string[], name: string) {
    return request(`/sites/${siteId}/clusters/${clusterId}/split`, {
      method: "POST",
      body: JSON.stringify({ keyword_ids: keywordIds, name }),
    });
  },

  async undoCluster(siteId: string) {
    return request(`/sites/${siteId}/clusters/undo`, { method: "POST" });
  },

  async getSiteDashboard(siteId: string): Promise<{
    kpis: Record<string, number>;
    trend: SiteTrendPoint[];
    recentSyncs: SyncJobRecord[];
    topOpportunities: RecommendationRecord[];
  }> {
    const raw = await request<{
      kpis: Record<string, number>;
      trend: SiteTrendPoint[];
      recent_syncs: RawSyncJob[];
      top_opportunities: RawRecommendation[];
    }>(`/sites/${siteId}/intelligence/dashboard`);
    return {
      kpis: raw.kpis,
      trend: raw.trend,
      recentSyncs: raw.recent_syncs.map(mapSyncJob),
      topOpportunities: raw.top_opportunities.map(mapRecommendation),
    };
  },

  async runAnalysis(siteId: string) {
    return request<Record<string, number>>(`/sites/${siteId}/intelligence/analyze`, {
      method: "POST",
    });
  },

  async listAnalysisResults(siteId: string): Promise<AnalysisResultRecord[]> {
    const rows = await request<RawAnalysisResult[]>(`/sites/${siteId}/intelligence/results`);
    return rows.map((r) => ({
      id: r.id,
      siteId: r.site_id,
      tenantId: r.tenant_id,
      analysisType: r.analysis_type,
      subjectType: r.subject_type,
      subjectId: r.subject_id,
      severity: r.severity,
      score: r.score,
      title: r.title,
      summary: r.summary,
      evidence: r.evidence,
      sourceBasis: r.source_basis,
      createdAt: r.created_at,
    }));
  },

  async listRecommendations(siteId: string): Promise<RecommendationRecord[]> {
    const rows = await request<RawRecommendation[]>(
      `/sites/${siteId}/intelligence/recommendations`,
    );
    return rows.map(mapRecommendation);
  },

  async decideRecommendation(
    siteId: string,
    recommendationId: string,
    decision: "approved" | "rejected",
    note?: string,
  ) {
    const raw = await request<RawRecommendation>(
      `/sites/${siteId}/intelligence/recommendations/${recommendationId}/decide`,
      {
        method: "POST",
        body: JSON.stringify({ decision, note }),
      },
    );
    return mapRecommendation(raw);
  },

  async listDomainEvents(siteId: string): Promise<DomainEventRecord[]> {
    const rows = await request<RawDomainEvent[]>(`/sites/${siteId}/intelligence/events`);
    return rows.map((e) => ({
      id: e.id,
      siteId: e.site_id,
      tenantId: e.tenant_id,
      eventType: e.event_type,
      aggregateType: e.aggregate_type,
      aggregateId: e.aggregate_id,
      payload: e.payload,
      actor: e.actor,
      occurredAt: e.occurred_at,
    }));
  },

  /* ---------- Multi-Provider AI & Decision Intelligence ---------- */
  async listAiCapabilities(): Promise<AiCapabilityDto[]> {
    return request<AiCapabilityDto[]>("/ai/capabilities");
  },

  async listAiProviders(): Promise<AiProviderDto[]> {
    return request<AiProviderDto[]>("/ai/providers");
  },

  async createAiProvider(body: {
    vendor: string;
    name: string;
    base_url?: string;
    api_key?: string;
    is_enabled?: boolean;
    capabilities?: string[];
  }): Promise<AiProviderDto> {
    return request<AiProviderDto>("/ai/providers", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async updateAiProvider(
    providerId: string,
    patch: {
      name?: string;
      base_url?: string;
      api_key?: string;
      is_enabled?: boolean;
    },
  ): Promise<AiProviderDto> {
    return request<AiProviderDto>(`/ai/providers/${providerId}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
  },

  async testAiProvider(providerId: string, modelId?: string) {
    const q = modelId ? `?model_id=${encodeURIComponent(modelId)}` : "";
    return request<{ ok: boolean; status: string; message: string; latency_ms: number }>(
      `/ai/providers/${providerId}/test${q}`,
      { method: "POST" },
    );
  },

  async discoverAiProviderModels(providerId: string): Promise<AiProviderDiscoveryDto> {
    return request<AiProviderDiscoveryDto>(`/ai/providers/${providerId}/discover-models`, {
      method: "POST",
    });
  },

  async testAiModel(modelId: string) {
    return request<{ ok: boolean; status: string; message: string; latency_ms: number }>(
      `/ai/models/${modelId}/test`,
      { method: "POST" },
    );
  },

  async registerAiModel(body: {
    provider_id: string;
    model_key: string;
    display_name: string;
    capabilities: string[];
    context_window?: number;
    input_cost_per_1m?: number;
    output_cost_per_1m?: number;
    avg_latency_ms?: number;
    quality_tier?: number;
  }): Promise<AiModelDto> {
    return request<AiModelDto>("/ai/models", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async updateAiModel(
    modelId: string,
    patch: {
      display_name?: string;
      capabilities?: string[];
      context_window?: number | null;
      input_cost_per_1m?: number | null;
      output_cost_per_1m?: number | null;
      quality_tier?: number;
      is_enabled?: boolean;
    },
  ): Promise<AiModelDto> {
    return request<AiModelDto>(`/ai/models/${modelId}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
  },

  async listAiTaskProfiles(): Promise<AiTaskProfileDto[]> {
    return request<AiTaskProfileDto[]>("/ai/task-profiles");
  },

  async updateAiTaskProfile(
    profileId: string,
    patch: {
      routing_preference?: AiTaskProfileDto["routing_preference"];
      confidence_threshold?: number;
      max_budget_usd_daily?: number;
      primary_provider_id?: string;
      primary_model_id?: string | null;
      fallback_enabled?: boolean;
      fallback_provider_id?: string;
      fallback_model_id?: string | null;
    },
  ): Promise<AiTaskProfileDto> {
    return request<AiTaskProfileDto>(`/ai/task-profiles/${profileId}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
  },

  async assignDefaultAiModel(body: {
    provider_id: string;
    model_id: string;
    overwrite_existing?: boolean;
  }): Promise<AiDefaultModelAssignDto> {
    return request<AiDefaultModelAssignDto>("/ai/task-profiles/default-model", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async testAiTaskRouting(profileId: string): Promise<AiTaskRoutingTestDto> {
    return request<AiTaskRoutingTestDto>(`/ai/task-profiles/${profileId}/test-routing`, {
      method: "POST",
    });
  },

  async addRoutingRule(
    profileId: string,
    body: { provider_id: string; model_id?: string; priority?: number; is_default?: boolean },
  ) {
    return request(`/ai/task-profiles/${profileId}/routing-rules`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async addFallbackRule(
    profileId: string,
    body: {
      from_provider_id?: string;
      fallback_provider_id: string;
      fallback_model_id?: string;
      priority?: number;
    },
  ) {
    return request(`/ai/task-profiles/${profileId}/fallback-rules`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async getAiUsage(days = 30): Promise<AiUsageSummaryDto> {
    return request<AiUsageSummaryDto>(`/ai/usage?days=${days}`);
  },

  async listAiLogs(limit = 30): Promise<AiRequestLogDto[]> {
    return request<AiRequestLogDto[]>(`/ai/logs?limit=${limit}`);
  },

  async listAiAuditLogs(limit = 30): Promise<AiAuditLogDto[]> {
    return request<AiAuditLogDto[]>(`/ai/audit-logs?limit=${limit}`);
  },

  /* ---------- Authentication & Session ---------- */
  async login(body: {
    email: string;
    password: string;
    tenant_id?: string | null;
  }): Promise<LoginResponseDto> {
    return withAuthLock(async () => {
      const res = await request<LoginResponseDto>("/auth/login", {
        method: "POST",
        body: JSON.stringify(body),
        skipAuth: true,
        retryOn401: false,
      });
      setAccessToken(res.access_token, res.expires_in);
      broadcastAuthEvent({
        type: "AUTH_LOGIN",
        tenantId: res.active_tenant.id,
      });
      return res;
    });
  },

  async refresh(): Promise<RefreshResponseDto> {
    return withAuthLock(async () => {
      const res = await request<RefreshResponseDto>("/auth/refresh", {
        method: "POST",
        skipAuth: true,
        retryOn401: false,
      });
      setAccessToken(res.access_token, res.expires_in);
      broadcastAuthEvent({ type: "AUTH_REFRESHED" });
      return res;
    });
  },

  async logout(): Promise<void> {
    return withAuthLock(async () => {
      try {
        await request<void>("/auth/logout", {
          method: "POST",
          retryOn401: false,
        });
      } finally {
        clearAccessToken();
        broadcastAuthEvent({ type: "AUTH_LOGOUT", reason: "logout" });
      }
    });
  },

  async logoutAll(): Promise<void> {
    return withAuthLock(async () => {
      try {
        await request<void>("/auth/logout-all", {
          method: "POST",
          retryOn401: false,
        });
      } finally {
        clearAccessToken();
        broadcastAuthEvent({ type: "AUTH_LOGOUT", reason: "logout_all" });
      }
    });
  },

  async getMe(): Promise<AuthMeResponseDto> {
    return request<AuthMeResponseDto>("/auth/me");
  },

  async switchTenant(tenantId: string): Promise<SwitchTenantResponseDto> {
    return withAuthLock(async () => {
      const res = await request<SwitchTenantResponseDto>("/auth/switch-tenant", {
        method: "POST",
        body: JSON.stringify({ tenant_id: tenantId }),
        retryOn401: false,
      });
      setAccessToken(res.access_token, res.expires_in);
      broadcastAuthEvent({
        type: "AUTH_TENANT_SWITCHED",
        tenantId: res.active_tenant.id,
      });
      return res;
    });
  },

  async changePassword(body: { current_password: string; new_password: string }): Promise<void> {
    return withAuthLock(async () => {
      await request<void>("/auth/password/change", {
        method: "POST",
        body: JSON.stringify(body),
        retryOn401: false,
      });
      clearAccessToken();
      broadcastAuthEvent({ type: "AUTH_LOGOUT", reason: "password_changed" });
    });
  },

  async acceptInvitation(body: {
    token: string;
    display_name: string;
    password: string;
  }): Promise<InvitationAcceptResponseDto> {
    return request<InvitationAcceptResponseDto>("/auth/invitations/accept", {
      method: "POST",
      body: JSON.stringify(body),
      skipAuth: true,
      retryOn401: false,
    });
  },

  async listPendingInvitations(): Promise<PendingInvitationDto[]> {
    return request<PendingInvitationDto[]>("/auth/invitations");
  },

  async acceptExistingInvitation(
    invitationId: string,
  ): Promise<ExistingInvitationAcceptResponseDto> {
    return request<ExistingInvitationAcceptResponseDto>(
      `/tenants/invitations/${invitationId}/accept`,
      { method: "POST" },
    );
  },

  async listProjects(params?: {
    siteId?: string | undefined;
    status?: ProjectStatus | undefined;
  }): Promise<ContentProjectDto[]> {
    const qs = new URLSearchParams();
    if (params?.siteId) qs.set("site_id", params.siteId);
    if (params?.status) qs.set("status", params.status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<ContentProjectDto[]>(`/projects${suffix}`);
  },

  async createProject(body: {
    site_id: string;
    title: string;
    slug?: string | undefined;
    language?: string | undefined;
    keyword_ids: string[];
    primary_keyword_id?: string | undefined;
  }): Promise<ContentProjectDto> {
    return request<ContentProjectDto>("/projects", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async getProject(projectId: string): Promise<ContentProjectDetailDto> {
    return request<ContentProjectDetailDto>(`/projects/${projectId}`);
  },

  async generateBrief(projectId: string): Promise<ContentBriefDto> {
    return request<ContentBriefDto>(`/projects/${projectId}/briefs/generate`, {
      method: "POST",
    });
  },

  async updateBrief(
    projectId: string,
    briefId: string,
    brief: BriefContentDto,
  ): Promise<ContentBriefDto> {
    return request<ContentBriefDto>(`/projects/${projectId}/briefs/${briefId}`, {
      method: "PATCH",
      body: JSON.stringify({ brief }),
    });
  },

  async submitBrief(projectId: string, briefId: string): Promise<ContentBriefDto> {
    return request<ContentBriefDto>(`/projects/${projectId}/briefs/${briefId}/submit`, {
      method: "POST",
    });
  },

  async decideBrief(
    projectId: string,
    briefId: string,
    decision: "approved" | "rejected",
    note?: string,
  ): Promise<ContentBriefDto> {
    return request<ContentBriefDto>(`/projects/${projectId}/briefs/${briefId}/decide`, {
      method: "POST",
      body: JSON.stringify({ decision, note }),
    });
  },

  async listArticles(projectId: string): Promise<ArticleDto[]> {
    return request<ArticleDto[]>(`/projects/${projectId}/articles`);
  },

  async getArticle(projectId: string, articleId: string): Promise<ArticleDto> {
    return request<ArticleDto>(`/projects/${projectId}/articles/${articleId}`);
  },

  async generateArticle(projectId: string): Promise<ArticleDto> {
    return request<ArticleDto>(`/projects/${projectId}/articles/generate`, {
      method: "POST",
    });
  },

  async updateArticle(
    projectId: string,
    articleId: string,
    body: {
      title: string;
      slug?: string | null | undefined;
      excerpt?: string | null | undefined;
      blocks: GutenbergBlockDto[];
    },
  ): Promise<ArticleDto> {
    return request<ArticleDto>(`/projects/${projectId}/articles/${articleId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  },

  async submitArticle(projectId: string, articleId: string): Promise<ArticleDto> {
    return request<ArticleDto>(`/projects/${projectId}/articles/${articleId}/submit`, {
      method: "POST",
    });
  },

  async decideArticle(
    projectId: string,
    articleId: string,
    decision: "approved" | "rejected",
    note?: string,
  ): Promise<ArticleDto> {
    return request<ArticleDto>(`/projects/${projectId}/articles/${articleId}/decide`, {
      method: "POST",
      body: JSON.stringify({ decision, note }),
    });
  },

  /* ---------- CP-03 SEO Enrichment & Trusted Sources ---------- */
  async listSeoEnrichments(
    projectId: string,
    articleId: string,
  ): Promise<ArticleSeoEnrichmentDto[]> {
    return request<ArticleSeoEnrichmentDto[]>(`/projects/${projectId}/articles/${articleId}/seo`);
  },

  async getSeoEnrichment(
    projectId: string,
    articleId: string,
    seoId: string,
  ): Promise<ArticleSeoEnrichmentDto> {
    return request<ArticleSeoEnrichmentDto>(
      `/projects/${projectId}/articles/${articleId}/seo/${seoId}`,
    );
  },

  async generateSeoEnrichment(
    projectId: string,
    articleId: string,
    body?: { include_ai_links?: boolean; custom_focus_keyword?: string | null },
  ): Promise<ArticleSeoEnrichmentDto> {
    return request<ArticleSeoEnrichmentDto>(
      `/projects/${projectId}/articles/${articleId}/seo/generate`,
      {
        method: "POST",
        body: JSON.stringify(body ?? { include_ai_links: true }),
      },
    );
  },

  async updateSeoEnrichment(
    projectId: string,
    articleId: string,
    seoId: string,
    body: {
      seo_title: string;
      meta_description: string;
      slug: string;
      canonical_url?: string | null;
      robots?: RobotsDirectiveDto;
      focus_keyword: string;
      secondary_keywords: string[];
      internal_links?: InternalLinkItemDto[] | null;
      external_links?: ExternalLinkItemDto[] | null;
    },
  ): Promise<ArticleSeoEnrichmentDto> {
    return request<ArticleSeoEnrichmentDto>(
      `/projects/${projectId}/articles/${articleId}/seo/${seoId}`,
      {
        method: "PATCH",
        body: JSON.stringify(body),
      },
    );
  },

  async suggestInternalLinks(
    projectId: string,
    articleId: string,
    seoId: string,
    maxSuggestions = 5,
  ): Promise<ArticleSeoEnrichmentDto> {
    return request<ArticleSeoEnrichmentDto>(
      `/projects/${projectId}/articles/${articleId}/seo/${seoId}/internal-links/suggest`,
      {
        method: "POST",
        body: JSON.stringify({ max_suggestions: maxSuggestions }),
      },
    );
  },

  async suggestExternalLinks(
    projectId: string,
    articleId: string,
    seoId: string,
    maxSuggestions = 5,
  ): Promise<ArticleSeoEnrichmentDto> {
    return request<ArticleSeoEnrichmentDto>(
      `/projects/${projectId}/articles/${articleId}/seo/${seoId}/external-links/suggest`,
      {
        method: "POST",
        body: JSON.stringify({ max_suggestions: maxSuggestions }),
      },
    );
  },

  async decideSeoLinks(
    projectId: string,
    articleId: string,
    seoId: string,
    decisions: Array<{
      link_type: "internal" | "external";
      target_url: string;
      decision: "approved" | "rejected";
    }>,
  ): Promise<ArticleSeoEnrichmentDto> {
    return request<ArticleSeoEnrichmentDto>(
      `/projects/${projectId}/articles/${articleId}/seo/${seoId}/links/decide`,
      {
        method: "POST",
        body: JSON.stringify({ decisions }),
      },
    );
  },

  async validateSeoEnrichment(
    projectId: string,
    articleId: string,
    seoId: string,
  ): Promise<SeoValidationReportDto> {
    return request<SeoValidationReportDto>(
      `/projects/${projectId}/articles/${articleId}/seo/${seoId}/validate`,
      { method: "POST" },
    );
  },

  async submitSeoEnrichment(
    projectId: string,
    articleId: string,
    seoId: string,
  ): Promise<ArticleSeoEnrichmentDto> {
    return request<ArticleSeoEnrichmentDto>(
      `/projects/${projectId}/articles/${articleId}/seo/${seoId}/submit`,
      { method: "POST" },
    );
  },

  async decideSeoEnrichment(
    projectId: string,
    articleId: string,
    seoId: string,
    decision: "approved" | "rejected",
    note?: string,
  ): Promise<ArticleSeoEnrichmentDto> {
    return request<ArticleSeoEnrichmentDto>(
      `/projects/${projectId}/articles/${articleId}/seo/${seoId}/decide`,
      {
        method: "POST",
        body: JSON.stringify({ decision, note }),
      },
    );
  },

  async listTrustedSources(siteId: string): Promise<TrustedExternalSourceDto[]> {
    return request<TrustedExternalSourceDto[]>(`/sites/${siteId}/trusted-sources`);
  },

  async createTrustedSource(
    siteId: string,
    body: { domain: string; label: string; category?: string; language?: string },
  ): Promise<TrustedExternalSourceDto> {
    return request<TrustedExternalSourceDto>(`/sites/${siteId}/trusted-sources`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async deleteTrustedSource(siteId: string, sourceId: string): Promise<void> {
    return request<void>(`/sites/${siteId}/trusted-sources/${sourceId}`, {
      method: "DELETE",
    });
  },

  async getOverviewReport(): Promise<OverviewReportDto> {
    return request<OverviewReportDto>("/reports/overview");
  },

  async getProductionReport(params?: {
    date_from?: string | undefined;
    date_to?: string | undefined;
    site_id?: string | null | undefined;
  }): Promise<ProductionReportDto> {
    const query = buildQuery(params);
    return request<ProductionReportDto>(`/reports/production${query}`);
  },

  async getSearchReport(params?: {
    date_from?: string | undefined;
    date_to?: string | undefined;
    site_id?: string | null | undefined;
    limit?: number | undefined;
  }): Promise<SearchReportDto> {
    const query = buildQuery(params);
    return request<SearchReportDto>(`/reports/search${query}`);
  },

  async getAiCostsReport(params?: {
    date_from?: string | undefined;
    date_to?: string | undefined;
    site_id?: string | null | undefined;
  }): Promise<AiCostsReportDto> {
    const query = buildQuery(params);
    return request<AiCostsReportDto>(`/reports/ai-costs${query}`);
  },

  async downloadReportExport(params: {
    report_type: ReportExportType;
    format: ReportExportFormat;
    date_from?: string | undefined;
    date_to?: string | undefined;
    site_id?: string | null | undefined;
  }): Promise<ReportExportDownload> {
    const query = buildQuery(params);
    const fallback = `report-${params.report_type}.${params.format}`;
    return requestBlob(`/reports/export${query}`, fallback);
  },

  async getTenantSettings(): Promise<TenantSettingsDto> {
    return request<TenantSettingsDto>("/tenants/settings");
  },

  async updateTenantSettings(body: TenantSettingsUpdateRequestDto): Promise<TenantSettingsDto> {
    return request<TenantSettingsDto>("/tenants/settings", {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  },

  async listTenantMembers(status?: TenantMemberStatus): Promise<TenantMemberDto[]> {
    const query = status ? buildQuery({ status }) : "";
    return request<TenantMemberDto[]>(`/tenants/members${query}`);
  },

  async updateTenantMember(
    userId: string,
    body: TenantMemberUpdateRequestDto,
  ): Promise<TenantMemberDto> {
    return request<TenantMemberDto>(`/tenants/members/${encodeURIComponent(userId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  },

  async listTenantInvitations(): Promise<TenantInvitationDto[]> {
    return request<TenantInvitationDto[]>("/tenants/invitations");
  },

  async createTenantInvitation(
    body: TenantInvitationCreateRequestDto,
  ): Promise<TenantInvitationCreateResponseDto> {
    return request<TenantInvitationCreateResponseDto>("/tenants/invitations", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async revokeTenantInvitation(invitationId: string): Promise<void> {
    return request<void>(`/tenants/invitations/${encodeURIComponent(invitationId)}`, {
      method: "DELETE",
    });
  },

  async resendTenantInvitation(invitationId: string): Promise<TenantInvitationCreateResponseDto> {
    return request<TenantInvitationCreateResponseDto>(
      `/tenants/invitations/${encodeURIComponent(invitationId)}/resend`,
      { method: "POST" },
    );
  },

  /* ---------- CP-07 Multi-Step Workflows & Approvals ---------- */
  async listWorkflowDefinitions(): Promise<WorkflowDefinitionDto[]> {
    return request<WorkflowDefinitionDto[]>("/workflows");
  },

  async getWorkflowDefinition(definitionId: string): Promise<WorkflowDefinitionDto> {
    return request<WorkflowDefinitionDto>(`/workflows/${encodeURIComponent(definitionId)}`);
  },

  async listWorkflowRuns(params?: {
    status?: WorkflowRunStatus | undefined;
    project_id?: string | undefined;
    site_id?: string | undefined;
    limit?: number | undefined;
    offset?: number | undefined;
  }): Promise<WorkflowRunDto[]> {
    const query = buildQuery(params);
    return request<WorkflowRunDto[]>(`/workflow-runs${query}`);
  },

  async startWorkflowRun(body: WorkflowRunStartRequestDto): Promise<WorkflowRunDto> {
    return request<WorkflowRunDto>("/workflow-runs", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async getWorkflowRun(runId: string): Promise<WorkflowRunDto> {
    return request<WorkflowRunDto>(`/workflow-runs/${encodeURIComponent(runId)}`);
  },

  async listWorkflowRunEvents(
    runId: string,
    params?: { limit?: number | undefined; offset?: number | undefined },
  ): Promise<WorkflowEventDto[]> {
    const query = buildQuery(params);
    return request<WorkflowEventDto[]>(
      `/workflow-runs/${encodeURIComponent(runId)}/events${query}`,
    );
  },

  async pauseWorkflowRun(
    runId: string,
    body: WorkflowRunControlRequestDto,
  ): Promise<WorkflowRunDto> {
    return request<WorkflowRunDto>(`/workflow-runs/${encodeURIComponent(runId)}/pause`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async resumeWorkflowRun(
    runId: string,
    body: WorkflowRunControlRequestDto,
  ): Promise<WorkflowRunDto> {
    return request<WorkflowRunDto>(`/workflow-runs/${encodeURIComponent(runId)}/resume`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async cancelWorkflowRun(
    runId: string,
    body: WorkflowRunControlRequestDto,
  ): Promise<WorkflowRunDto> {
    return request<WorkflowRunDto>(`/workflow-runs/${encodeURIComponent(runId)}/cancel`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async recoverWorkflowRun(
    runId: string,
    body: WorkflowRunRecoverRequestDto,
  ): Promise<WorkflowRunDto> {
    return request<WorkflowRunDto>(`/workflow-runs/${encodeURIComponent(runId)}/recover`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async decideWorkflowApproval(
    approvalId: string,
    body: WorkflowApprovalDecisionRequestDto,
  ): Promise<WorkflowApprovalRequestDto> {
    return request<WorkflowApprovalRequestDto>(
      `/workflow-approvals/${encodeURIComponent(approvalId)}/decision`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    );
  },
};

export interface AuthUserDto {
  id: string;
  email: string;
  display_name: string;
  status: string;
  must_change_password: boolean;
  is_platform_admin: boolean;
  last_login_at: string | null;
}

export interface AuthTenantSummaryDto {
  id: string;
  name: string;
  role: "owner" | "admin" | "editor" | "viewer" | string;
  status: string;
  is_default: boolean;
}

export interface LoginResponseDto {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  csrf_token: string;
  user: AuthUserDto;
  active_tenant: AuthTenantSummaryDto;
  memberships: AuthTenantSummaryDto[];
}

export interface RefreshResponseDto {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  csrf_token: string;
}

export interface SwitchTenantResponseDto {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  csrf_token: string;
  active_tenant: AuthTenantSummaryDto;
}

export interface AuthMeResponseDto {
  user: AuthUserDto;
  active_tenant: AuthTenantSummaryDto;
  memberships: AuthTenantSummaryDto[];
}

export interface InvitationAcceptResponseDto {
  user: AuthUserDto;
  tenant_id: string;
  role: string;
}

export interface PendingInvitationDto {
  id: string;
  tenant_id: string;
  tenant_name: string;
  role: "owner" | "admin" | "editor" | "viewer";
  invited_by: string | null;
  expires_at: string;
  created_at: string;
}

export interface ExistingInvitationAcceptResponseDto {
  tenant_id: string;
  tenant_name: string;
  role: "owner" | "admin" | "editor" | "viewer";
  status: "active";
}

export type ProjectStatus = "draft" | "brief_generated" | "in_review" | "approved" | "rejected";
export type BriefStatus = "draft" | "pending_approval" | "approved" | "rejected";

export interface BriefOutlineItemDto {
  level: "h2" | "h3";
  heading: string;
  notes: string;
}

export interface BriefInternalLinkCandidateDto {
  title: string;
  url: string;
  anchor_hint: string;
}

export interface BriefContentDto {
  search_goal: string;
  search_intent: string;
  target_audience: string;
  language: string;
  suggested_title: string;
  seo_title: string;
  meta_description: string;
  outline: BriefOutlineItemDto[];
  questions_to_answer: string[];
  entities_and_terms: string[];
  internal_link_candidates: BriefInternalLinkCandidateDto[];
  sources_and_references: string[];
  tone_and_style: string;
  suggested_word_count: number;
}

export interface ContentProjectKeywordDto {
  id: string;
  keyword_id: string;
  keyword: string;
  role: "primary" | "secondary";
}

export interface ContentBriefDto {
  id: string;
  project_id: string;
  site_id: string;
  tenant_id: string;
  version: number;
  status: BriefStatus;
  eligible_for_production: boolean;
  brief: BriefContentDto;
  ai_provider_name: string | null;
  ai_model_key: string | null;
  ai_correlation_id: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  measured_cost_usd: number | null;
  estimated_cost_usd: number | null;
  cost_basis: "measured" | "estimated" | "unknown";
  submitted_by: string | null;
  submitted_at: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  decision_note: string | null;
  created_at: string;
  updated_at: string;
}

export interface ContentProjectDto {
  id: string;
  site_id: string;
  tenant_id: string;
  title: string;
  slug: string | null;
  status: ProjectStatus;
  language: string;
  created_by: string | null;
  approved_brief_id: string | null;
  approved_article_id?: string | null;
  approved_seo_enrichment_id?: string | null;
  keywords: ContentProjectKeywordDto[];
  latest_brief: ContentBriefDto | null;
  created_at: string;
  updated_at: string;
}

export interface ContentProjectDetailDto extends ContentProjectDto {
  briefs: ContentBriefDto[];
}

export type ArticleStatus = "draft" | "pending_approval" | "approved" | "rejected";

export interface ImageBlockDto {
  type: "core/image";
  src?: string;
  media_asset_id?: string | null;
  alt?: string;
  caption?: string;
}

export type GutenbergBlockDto =
  | { type: "core/heading"; level: 2 | 3 | 4; content: string }
  | { type: "core/paragraph"; content: string }
  | { type: "core/list"; ordered: boolean; items: string[] }
  | { type: "core/quote"; content: string; citation?: string }
  | { type: "core/code"; content: string; language?: string }
  | { type: "core/separator"; style?: "default" | "wide" | "dots" }
  | ImageBlockDto;

export interface ArticleDto {
  id: string;
  project_id: string;
  site_id: string;
  tenant_id: string;
  brief_id: string;
  version: number;
  status: ArticleStatus;
  ready_for_handoff: boolean;
  title: string;
  slug: string | null;
  excerpt: string | null;
  language: string;
  blocks: GutenbergBlockDto[];
  serialized_html: string;
  word_count: number;
  ai_provider_name: string | null;
  ai_model_key: string | null;
  ai_correlation_id: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  measured_cost_usd: number | null;
  estimated_cost_usd: number | null;
  cost_basis: "measured" | "estimated" | "unknown";
  submitted_by: string | null;
  submitted_at: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  decision_note: string | null;
  created_at: string;
  updated_at: string;
}

export type SeoEnrichmentStatus = "draft" | "pending_approval" | "approved" | "rejected";
export type LinkOrigin = "deterministic" | "ai_suggested" | "curated" | "manual";
export type LinkApprovalStatus = "auto_approved" | "pending" | "approved" | "rejected";

export interface RobotsDirectiveDto {
  index: boolean;
  follow: boolean;
}

export interface InternalLinkItemDto {
  target_page_id: string | null;
  target_url: string;
  target_title: string;
  anchor_text: string;
  origin: LinkOrigin;
  approval_status: LinkApprovalStatus;
  matched_keyword: string | null;
}

export interface ExternalLinkItemDto {
  url: string;
  domain: string;
  anchor_text: string;
  title: string | null;
  origin: LinkOrigin;
  is_trusted_source: boolean;
  approval_status: LinkApprovalStatus;
}

export interface SeoValidationCheckDto {
  code: string;
  label: string;
  status: "pass" | "warn" | "fail";
  score_awarded: number;
  max_score: number;
  message: string;
}

export interface SeoValidationReportDto {
  score: number;
  passed: boolean;
  checks: SeoValidationCheckDto[];
}

export interface TrustedExternalSourceDto {
  id: string;
  tenant_id: string;
  site_id: string | null;
  domain: string;
  label: string;
  category: string;
  language: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface ArticleSeoEnrichmentDto {
  id: string;
  project_id: string;
  site_id: string;
  tenant_id: string;
  article_id: string;
  version: number;
  status: SeoEnrichmentStatus;
  ready_for_handoff: boolean;
  seo_title: string;
  meta_description: string;
  slug: string;
  canonical_url: string | null;
  robots: RobotsDirectiveDto;
  focus_keyword: string;
  secondary_keywords: string[];
  internal_links: InternalLinkItemDto[];
  external_links: ExternalLinkItemDto[];
  structured_data: Record<string, unknown>;
  rank_math_payload: Record<string, unknown>;
  seo_score: number;
  validation_results: SeoValidationCheckDto[];
  validation_passed: boolean;
  ai_provider_name: string | null;
  ai_model_key: string | null;
  ai_correlation_id: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  measured_cost_usd: number | null;
  estimated_cost_usd: number | null;
  cost_basis: "measured" | "estimated" | "unknown";
  submitted_by: string | null;
  submitted_at: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  decision_note: string | null;
  created_at: string;
  updated_at: string;
}

export interface WordPressConnectionTestResponseDto {
  ok: boolean;
  provider: string;
  message: string;
  details: Record<string, unknown>;
}

export interface WordPressCapabilityDto {
  id: string;
  tenant_id: string;
  site_id: string;
  wp_version: string | null;
  rest_api_available: boolean;
  gutenberg_supported: boolean;
  post_types: Array<Record<string, unknown>>;
  categories: Array<Record<string, unknown>>;
  tags: Array<Record<string, unknown>>;
  media_upload_supported: boolean;
  rankmath_detected: boolean;
  rankmath_advertised_mode: "rest_meta" | "rankmath_api" | "none";
  rankmath_write_verified: boolean;
  icpe_correlation_meta_advertised: boolean;
  icpe_correlation_meta_verified: boolean;
  discovered_at: string | null;
  updated_at: string;
}

export interface WordPressPreflightIssueDto {
  code: string;
  message: string;
  field: string | null;
}

export interface WordPressPreflightReportDto {
  ok: boolean;
  project_id: string;
  site_id: string;
  tenant_id: string;
  article_id: string | null;
  article_version: number | null;
  seo_enrichment_id: string | null;
  seo_version: number | null;
  language: string;
  block_count: number;
  word_count: number;
  serialized_html_preview: string;
  blocking_errors: WordPressPreflightIssueDto[];
  warnings: WordPressPreflightIssueDto[];
}

export interface WordPressPostMappingDto {
  id: string;
  tenant_id: string;
  site_id: string;
  project_id: string;
  article_id: string;
  article_version: number;
  seo_enrichment_id: string;
  seo_version: number;
  wp_post_id: string;
  wp_post_type: string;
  requested_status: "draft";
  remote_status: string | null;
  remote_modified_gmt: string | null;
  wp_edit_url: string | null;
  wp_preview_url: string | null;
  sync_status: string;
  seo_sync_error: string | null;
  last_synced_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WordPressSyncEventDto {
  id: string;
  tenant_id: string;
  job_id: string;
  step: string;
  status: string;
  details_json: Record<string, unknown>;
  created_at: string;
}

export interface WordPressSyncJobDto {
  id: string;
  tenant_id: string;
  site_id: string;
  project_id: string;
  article_id: string;
  article_version: number;
  seo_enrichment_id: string;
  seo_version: number;
  idempotency_key: string;
  job_type: string;
  requested_status: "draft";
  status: string;
  worker_id: string | null;
  fencing_token: number;
  lease_expires_at: string | null;
  attempt_count: number;
  max_attempts: number;
  next_retry_at: string | null;
  approved_by: string | null;
  approved_at: string | null;
  wp_post_id: string | null;
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
  events: WordPressSyncEventDto[];
}

export type MediaAssetStatus =
  "uploading" | "processing" | "ready" | "failed" | "archived" | "deleting";

export type WordPressMediaSyncStatus =
  "pending" | "uploading" | "synced" | "requires_attention" | "failed";

export type WordPressMediaJobStatus =
  "queued" | "running" | "completed" | "requires_attention" | "failed" | "cancelled";

export interface WordPressMediaMappingDto {
  id: string;
  tenant_id: string;
  site_id: string;
  media_asset_id: string;
  wp_media_object_id?: string | null;
  sha256_uploaded: string;
  wp_media_id: string | null;
  wp_source_url: string | null;
  wp_mime_type: string | null;
  sync_status: WordPressMediaSyncStatus;
  last_error: string | null;
  last_synced_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WordPressMediaSyncJobDto {
  id: string;
  tenant_id: string;
  site_id: string;
  media_asset_id: string;
  status: WordPressMediaJobStatus;
  worker_id: string | null;
  fencing_token: number;
  lease_expires_at: string | null;
  attempt_count: number;
  max_attempts: number;
  next_retry_at: string | null;
  approved_by: string | null;
  approved_at: string | null;
  wp_media_id: string | null;
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface MediaAssetDto {
  id: string;
  tenant_id: string;
  site_id: string | null;
  sha256_original: string;
  original_filename: string;
  mime_type: string;
  byte_size: number;
  derived_byte_size: number;
  width: number;
  height: number;
  title: string;
  alt_text: string;
  caption: string;
  category: string;
  tags: string[];
  status: MediaAssetStatus;
  error_code: string | null;
  error_message: string | null;
  variants: Record<string, unknown>;
  preview_url: string | null;
  thumb_url: string | null;
  usage_count: number;
  deduplicated: boolean;
  wordpress_mappings: WordPressMediaMappingDto[];
  created_at: string;
  updated_at: string;
}

export interface MediaAssetListResponseDto {
  items: MediaAssetDto[];
  total: number;
  limit: number;
  offset: number;
}

export interface MediaAssetUpdateRequestDto {
  title?: string;
  alt_text?: string;
  caption?: string;
  category?: string;
  tags?: string[];
}

export interface WordPressMediaResolveRequestDto {
  action: "attach_existing" | "confirm_no_remote_media";
  wp_media_id?: string | undefined;
  note?: string | undefined;
}
