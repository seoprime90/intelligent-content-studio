/**
 * Frontend view-model types. These mirror the *expected* shape of the future
 * FastAPI contracts. Every entity carries a tenantId so the UI never assumes
 * single-tenancy, even though V1 UX shows one workspace.
 */
export type TenantId = string;

export type LifecycleStage =
  "keyword_planning" | "drafting" | "assembly" | "seo_prep" | "review" | "ready" | "published";

export type ServiceStatus = "not_connected" | "planned";

export interface ContentProject {
  id: string;
  tenantId: TenantId;
  title: string;
  primaryKeyword: string;
  stage: LifecycleStage;
  owner: string;
  articleCount: number;
  updatedAt: string; // ISO
}

export interface Kpi {
  id: string;
  label: string;
  value: number;
  unit?: string;
  deltaPct?: number;
  hint: string;
}

export interface ActivityItem {
  id: string;
  tenantId: TenantId;
  actor: string;
  action: string;
  target: string;
  at: string; // ISO
}

export interface ExternalService {
  id: string;
  name: string;
  description: string;
  category: "cms" | "seo" | "storage" | "infra" | "ai" | "automation" | "backend";
  status: ServiceStatus;
}

/* ---------- Keyword Intelligence (UI-01) ---------- */
export type SiteId = string;
export type SiteStatus = "active" | "inactive";
export type SiteIntegration = "wordpress" | "rankmath" | "gsc";
/** Demo-only indicator. "demo_connected" never means a real connection exists. */
export type IntegrationIndicator = "demo_connected" | "not_connected" | "unavailable" | "error";

export interface Site {
  siteId: SiteId;
  tenantId: TenantId;
  name: string;
  domain: string;
  status: SiteStatus;
  connections: Record<SiteIntegration, IntegrationIndicator>;
  lastSyncAt: string | null; // ISO
}

export type KeywordKpiKey =
  | "indexed_pages"
  | "keywords"
  | "clusters"
  | "content_opportunities"
  | "update_opportunities"
  | "internal_links";

export interface SiteTrendPoint {
  date: string; // ISO date
  clicks: number;
  impressions: number;
  ctr: number; // percent
  position: number;
}

export interface SiteActivity {
  id: string;
  siteId: SiteId;
  tenantId: TenantId;
  action: string;
  target: string;
  at: string;
}

export interface SiteOpportunity {
  id: string;
  siteId: SiteId;
  tenantId: TenantId;
  kind: "new_content" | "update" | "internal_link";
  keyword: string;
  detail: string;
  impact: "high" | "medium" | "low";
}

export interface SiteDashboardData {
  siteId: SiteId;
  tenantId: TenantId;
  kpis: Record<KeywordKpiKey, number>;
  trend: SiteTrendPoint[];
  activity: SiteActivity[];
  opportunities: SiteOpportunity[];
}

/* ---------- Keyword Intelligence (UI-02) ---------- */
export type ContentType = "post" | "page";
export type WpStatus = "publish" | "draft" | "pending" | "private";

/** Demo WordPress snapshot row. Never loaded from a real WordPress site. */
export interface ContentItem {
  id: string;
  siteId: SiteId;
  tenantId: TenantId;
  title: string;
  slug: string;
  type: ContentType;
  wpStatus: WpStatus;
  category: string;
  modifiedAt: string; // ISO
  gscClicks: number | null;
  primaryKeywordId: string | null;
  focusKeyword: string | null;
}

export type SearchIntent = "informational" | "commercial" | "transactional" | "navigational";
export type KeywordAssociation = "primary" | "secondary" | "unassigned";
export type KeywordStatus = "tracked" | "new" | "ignored";

export interface GscMetrics {
  clicks: number;
  impressions: number;
  ctr: number; // percent
  position: number;
}

export interface KeywordRecord {
  id: string;
  siteId: SiteId;
  tenantId: TenantId;
  keyword: string;
  association: KeywordAssociation;
  contentId: string | null;
  clusterId: string | null;
  gsc: GscMetrics | null;
  /** 0–100 demo heuristic. */
  opportunityScore: number;
  status: KeywordStatus;
  /** GSC does not supply search volume; null means "unknown", never 0. */
  searchVolume: { value: number; source: string } | null;
}

export type ReviewState = "suggested" | "approved" | "overridden";

export interface IntentClassification {
  id: string;
  siteId: SiteId;
  tenantId: TenantId;
  targetType: "keyword" | "content";
  targetId: string;
  suggested: SearchIntent;
  confidence: number; // 0–1
  explanation: string;
  evidence: string[];
  review: ReviewState;
  finalIntent: SearchIntent;
  overrideNote?: string;
}

export type ClusterStatus = "suggested" | "approved" | "rejected";

export interface TopicCluster {
  id: string;
  siteId: SiteId;
  tenantId: TenantId;
  name: string;
  primaryTopic: string;
  keywordIds: string[];
  confidence: number; // 0–1
  status: ClusterStatus;
}

export interface ClusterHistoryEntry {
  version: number;
  siteId: SiteId;
  tenantId: TenantId;
  action: "create" | "edit" | "move" | "merge" | "split" | "status" | "auto_cluster";
  summary: string;
  at: string;
}

/* ---------- Live FastAPI SEO Intelligence Contracts (ICPE-FOUNDATION-001) ---------- */
export type DataSourceMode = "live" | "demo";
export type KeywordRole = "primary" | "secondary";
export type MappingReviewStatus = "suggested" | "approved" | "rejected";

export interface PageKeywordMapping {
  id: string;
  siteId: SiteId;
  tenantId: TenantId;
  pageId: string;
  pageTitle: string;
  pageUrl: string;
  keywordId: string;
  keyword: string;
  role: KeywordRole;
  source: string;
  confidence: number;
  reviewStatus: MappingReviewStatus;
  reviewedBy: string | null;
  reviewedAt: string | null;
}

export interface SyncHistoryEntry {
  id: string;
  provider: string;
  action: string;
  status: string;
  recordsRead: number;
  recordsWritten: number;
  details: Record<string, unknown>;
  recordedAt: string;
}

export interface SyncJobRecord {
  id: string;
  siteId: SiteId;
  tenantId: TenantId;
  jobType: string;
  status: string;
  periodStart: string | null;
  periodEnd: string | null;
  triggeredBy: string;
  itemsDiscovered: number;
  itemsUpserted: number;
  errorMessage: string | null;
  startedAt: string | null;
  finishedAt: string | null;
  createdAt: string;
  history: SyncHistoryEntry[];
}

export interface AnalysisResultRecord {
  id: string;
  siteId: SiteId;
  tenantId: TenantId;
  analysisType: "cannibalization" | "content_gap" | "weak_page" | "opportunity" | string;
  subjectType: string;
  subjectId: string;
  severity: "high" | "medium" | "low" | string;
  score: number;
  title: string;
  summary: string;
  evidence: Record<string, unknown>;
  sourceBasis: string;
  createdAt: string;
}

export interface RecommendationRecord {
  id: string;
  siteId: SiteId;
  tenantId: TenantId;
  recType: string;
  targetKeywordId: string | null;
  targetPageId: string | null;
  title: string;
  rationale: string;
  suggestedAction: Record<string, unknown>;
  origin: "rule_engine" | "ai_generated" | string;
  confidence: number;
  approvalStatus: "pending" | "approved" | "rejected" | "applied" | string;
  approvedBy: string | null;
  approvedAt: string | null;
  decisionNote: string | null;
  createdAt: string;
}

export interface DomainEventRecord {
  id: string;
  siteId: SiteId | null;
  tenantId: TenantId;
  eventType: string;
  aggregateType: string;
  aggregateId: string;
  payload: Record<string, unknown>;
  actor: string;
  occurredAt: string;
}
