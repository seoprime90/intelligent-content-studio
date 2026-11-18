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
