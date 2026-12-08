/**
 * Frozen TypeScript contracts for CP-07 Multi-Step Content Workflow Orchestration.
 * Mirrors the frozen backend schema, state machines, and API v1 contracts in
 * `docs/architecture/content-production-cp07.md`.
 */

export type WorkflowRunStatus =
  | "queued"
  | "running"
  | "waiting_approval"
  | "waiting_external"
  | "retry_scheduled"
  | "paused"
  | "completed"
  | "failed"
  | "requires_attention"
  | "cancelled";

export type WorkflowStepStatus =
  | "pending"
  | "running"
  | "completed"
  | "waiting_approval"
  | "waiting_external"
  | "retry_scheduled"
  | "failed"
  | "skipped"
  | "requires_attention"
  | "cancelled";

export type WorkflowApprovalTargetType =
  "brief" | "article" | "seo_links" | "seo_enrichment" | "recommendation" | "wp_draft_gate";

export type WorkflowApprovalStatus = "pending" | "approved" | "rejected" | "cancelled" | "expired";

export type WorkflowRequiredRole = "editor" | "admin" | "owner";

export interface WorkflowDefinitionDto {
  id: string;
  tenant_id: string;
  template_key: string;
  name: string;
  current_version: number;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface WorkflowStepRunDto {
  id: string;
  tenant_id: string;
  run_id: string;
  step_key: string;
  attempt: number;
  status: WorkflowStepStatus;
  domain_job_id: string | null;
  error_code: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkflowApprovalRequestDto {
  id: string;
  tenant_id: string;
  run_id: string;
  step_key: string;
  target_type: WorkflowApprovalTargetType;
  target_id: string;
  required_role: WorkflowRequiredRole;
  status: WorkflowApprovalStatus;
  version: number;
  requested_at: string;
  expires_at: string;
  decided_by: string | null;
  decided_at: string | null;
  decision_reason: string | null;
}

export interface WorkflowRunDto {
  id: string;
  tenant_id: string;
  definition_version_id: string;
  project_id: string;
  site_id: string;
  status: WorkflowRunStatus;
  current_step_key: string | null;
  version: number;
  attempt_count: number;
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  updated_at: string;
  steps?: WorkflowStepRunDto[];
  approvals?: WorkflowApprovalRequestDto[];
}

export interface WorkflowEventDto {
  id: string;
  tenant_id: string;
  run_id: string;
  step_key: string | null;
  event_type: string;
  actor_type: string;
  actor_id: string | null;
  details_json: Record<string, unknown>;
  created_at: string;
}

export interface WorkflowRunStartRequestDto {
  definition_id: string;
  version: number;
  project_id: string;
  site_id: string;
  idempotency_key: string;
}

export interface WorkflowRunControlRequestDto {
  expected_version: number;
  reason?: string | null;
}

export interface WorkflowApprovalDecisionRequestDto {
  decision: "approved" | "rejected";
  expected_version: number;
  reason?: string | null;
}

export type WorkflowRecoverAction = "reopen_approval" | "retry_step" | "cancel";

export interface WorkflowRunRecoverRequestDto {
  action: WorkflowRecoverAction;
  expected_version: number;
  reason?: string | null;
}
