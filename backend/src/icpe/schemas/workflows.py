"""Frozen Pydantic contracts for CP-07 Multi-Step Content Workflow Orchestration."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from icpe.schemas.seo import LinkDecisionItem

WorkflowRunStatus = Literal[
    "queued",
    "running",
    "waiting_approval",
    "waiting_external",
    "retry_scheduled",
    "paused",
    "completed",
    "failed",
    "requires_attention",
    "cancelled",
]

WorkflowStepStatus = Literal[
    "pending",
    "running",
    "completed",
    "waiting_approval",
    "waiting_external",
    "retry_scheduled",
    "failed",
    "skipped",
    "requires_attention",
    "cancelled",
]

WorkflowApprovalTargetType = Literal[
    "brief",
    "article",
    "seo_links",
    "seo_enrichment",
    "recommendation",
    "wp_draft_gate",
]

WorkflowApprovalStatus = Literal[
    "pending",
    "approved",
    "rejected",
    "cancelled",
    "expired",
]

WorkflowRequiredRole = Literal["editor", "admin", "owner"]
WorkflowRecoverAction = Literal["reopen_approval", "cancel"]


class WorkflowDefinitionRead(BaseModel):
    """Read contract for a tenant workflow definition."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: str
    tenant_id: str
    template_key: str
    name: str
    current_version: int
    enabled: bool
    created_at: datetime
    updated_at: datetime


class WorkflowStepRunRead(BaseModel):
    """Read contract for a workflow step run."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: str
    tenant_id: str
    run_id: str
    step_key: str
    attempt: int
    status: WorkflowStepStatus
    domain_job_id: str | None
    error_code: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class WorkflowApprovalRequestRead(BaseModel):
    """Read contract for a workflow approval request."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: str
    tenant_id: str
    run_id: str
    step_key: str
    target_type: WorkflowApprovalTargetType
    target_id: str
    required_role: WorkflowRequiredRole
    status: WorkflowApprovalStatus
    version: int
    requested_at: datetime
    expires_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    decision_reason: str | None


class WorkflowRunRead(BaseModel):
    """Read contract for a workflow run."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: str
    tenant_id: str
    definition_version_id: str
    project_id: str
    site_id: str
    status: WorkflowRunStatus
    current_step_key: str | None
    version: int
    attempt_count: int
    error_code: str | None
    error_message: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime
    steps: list[WorkflowStepRunRead] | None = None
    approvals: list[WorkflowApprovalRequestRead] | None = None


class WorkflowEventRead(BaseModel):
    """Read contract for a redacted workflow audit event."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: str
    tenant_id: str
    run_id: str
    step_key: str | None
    event_type: str
    actor_type: str
    actor_id: str | None
    details_json: dict[str, Any]
    created_at: datetime


class WorkflowRunStartRequest(BaseModel):
    """Request payload to start a workflow run."""

    model_config = ConfigDict(frozen=True)

    definition_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)
    project_id: str = Field(min_length=1, max_length=64)
    site_id: str = Field(min_length=1, max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=128)


class WorkflowRunControlRequest(BaseModel):
    """Request payload for pause/resume/cancel commands."""

    model_config = ConfigDict(frozen=True)

    expected_version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=500)


class WorkflowApprovalDecisionRequest(BaseModel):
    """Request payload for approving or rejecting a workflow approval gate."""

    model_config = ConfigDict(frozen=True)

    decision: Literal["approved", "rejected"]
    expected_version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=500)
    link_decisions: list[LinkDecisionItem] | None = None


class WorkflowRunRecoverRequest(BaseModel):
    """Request payload for operator recovery from `requires_attention`."""

    model_config = ConfigDict(frozen=True)

    action: WorkflowRecoverAction
    expected_version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=500)
