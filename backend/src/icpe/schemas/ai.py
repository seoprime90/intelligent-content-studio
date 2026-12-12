"""Pydantic schemas for Multi-Provider AI & Decision Intelligence APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

RoutingPreference = Literal["quality_first", "cost_first", "latency_first", "balanced"]


class AICapabilityRead(BaseModel):
    id: str
    name: str
    description: str
    input_formats: list[str]
    output_formats: list[str]


class AIModelCreate(BaseModel):
    provider_id: str
    model_key: str = Field(min_length=1, max_length=150)
    display_name: str = Field(min_length=1, max_length=200)
    capabilities: list[str] = Field(min_length=1)
    context_window: int | None = None
    input_cost_per_1m: float | None = Field(default=None, ge=0.0)
    output_cost_per_1m: float | None = Field(default=None, ge=0.0)
    avg_latency_ms: int | None = Field(default=None, ge=0)
    quality_tier: int = Field(default=3, ge=1, le=5)
    is_enabled: bool = True


class AIModelUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    capabilities: list[str] | None = Field(default=None, min_length=1)
    context_window: int | None = Field(default=None, ge=1)
    input_cost_per_1m: float | None = Field(default=None, ge=0.0)
    output_cost_per_1m: float | None = Field(default=None, ge=0.0)
    quality_tier: int | None = Field(default=None, ge=1, le=5)
    is_enabled: bool | None = None


class AIModelRead(BaseModel):
    id: str
    provider_id: str
    model_key: str
    display_name: str
    capabilities: list[str]
    context_window: int | None = None
    input_cost_per_1m: float | None = None
    output_cost_per_1m: float | None = None
    avg_latency_ms: int | None = None
    quality_tier: int
    is_enabled: bool


class AIProviderCreate(BaseModel):
    vendor: str = Field(min_length=2, max_length=64)
    name: str = Field(min_length=1, max_length=150)
    adapter_type: str | None = None
    base_url: str = ""
    api_key: str | None = Field(
        default=None,
        description="Provider API key. Encrypted server-side via Fernet; never returned.",
    )
    is_enabled: bool = True
    capabilities: list[str] | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class AIProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    base_url: str | None = None
    api_key: str | None = None
    is_enabled: bool | None = None
    config: dict[str, Any] | None = None


class AIProviderRead(BaseModel):
    id: str
    tenant_id: str
    vendor: str
    name: str
    adapter_type: str
    base_url: str
    is_enabled: bool
    health_status: str
    failure_count: int
    has_credentials: bool
    last_checked_at: datetime | None = None
    last_error: str | None = None
    capabilities: list[str]
    models: list[AIModelRead] = Field(default_factory=list)


class ProviderTestResultRead(BaseModel):
    ok: bool
    status: str
    message: str
    latency_ms: int


class DiscoveredModelRead(BaseModel):
    id: str
    owned_by: str | None = None
    already_registered: bool = False


class ProviderModelDiscoveryRead(BaseModel):
    ok: bool
    status: str
    message: str
    latency_ms: int
    models: list[DiscoveredModelRead] = Field(default_factory=list)


class RoutingRuleCreate(BaseModel):
    provider_id: str
    model_id: str | None = None
    priority: int = Field(default=10, ge=1, le=1000)
    is_default: bool = False
    is_enabled: bool = True


class RoutingRuleRead(BaseModel):
    id: str
    provider_id: str
    model_id: str | None = None
    priority: int
    is_default: bool
    is_enabled: bool


class FallbackRuleCreate(BaseModel):
    from_provider_id: str | None = None
    fallback_provider_id: str
    fallback_model_id: str | None = None
    priority: int = Field(default=10, ge=1, le=1000)
    is_enabled: bool = True


class FallbackRuleRead(BaseModel):
    id: str
    from_provider_id: str | None = None
    fallback_provider_id: str
    fallback_model_id: str | None = None
    priority: int
    is_enabled: bool


class TaskProfileUpdate(BaseModel):
    routing_preference: RoutingPreference | None = None
    confidence_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    max_budget_usd_daily: float | None = Field(default=None, ge=0.0)
    primary_provider_id: str | None = None
    primary_model_id: str | None = None
    fallback_enabled: bool | None = None
    fallback_provider_id: str | None = None
    fallback_model_id: str | None = None


class DefaultModelAssignRequest(BaseModel):
    provider_id: str
    model_id: str
    overwrite_existing: bool = False


class DefaultModelAssignRead(BaseModel):
    provider_id: str
    model_id: str
    model_key: str
    updated_profile_keys: list[str] = Field(default_factory=list)
    skipped_profile_keys: list[str] = Field(default_factory=list)


class ResolvedRouteCandidateRead(BaseModel):
    provider_id: str
    provider_name: str
    model_id: str | None = None
    model_key: str | None = None
    priority: int
    is_fallback: bool


class TaskRoutingTestRead(BaseModel):
    ok: bool
    status: str
    message: str
    latency_ms: int
    task_key: str
    required_capability: str
    resolved_provider_id: str | None = None
    resolved_provider_name: str | None = None
    resolved_model_id: str | None = None
    resolved_model_key: str | None = None
    used_fallback: bool = False
    candidates: list[ResolvedRouteCandidateRead] = Field(default_factory=list)


class TaskProfileRead(BaseModel):
    id: str
    tenant_id: str
    task_key: str
    name: str
    required_capability: str
    routing_preference: str
    confidence_threshold: float
    max_budget_usd_daily: float | None = None
    timeout_seconds: float
    max_retries: int
    routing_rules: list[RoutingRuleRead] = Field(default_factory=list)
    fallback_rules: list[FallbackRuleRead] = Field(default_factory=list)


class AIUsageSummaryRead(BaseModel):
    days: int
    total_requests: int
    total_input_tokens: int
    total_output_tokens: int
    measured_cost_usd: float
    estimated_cost_usd: float
    by_provider: list[dict[str, Any]]


class AIRequestLogRead(BaseModel):
    id: str
    correlation_id: str
    task_key: str
    capability: str
    provider_name: str
    model_key: str
    attempt_number: int
    is_fallback: bool
    latency_ms: int
    status: str
    error_code: str | None = None
    error_message: str | None = None
    response_meta: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class AIEvaluationCreate(BaseModel):
    task_key: str
    dataset_name: str
    provider_name: str
    model_key: str
    sample_count: int = Field(ge=1)
    accuracy_score: float | None = Field(default=None, ge=0.0, le=1.0)
    avg_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    avg_latency_ms: float | None = Field(default=None, ge=0.0)
    total_cost_usd: float | None = Field(default=None, ge=0.0)
    notes: str | None = None


class AIEvaluationRead(BaseModel):
    id: str
    task_key: str
    dataset_name: str
    provider_name: str
    model_key: str
    sample_count: int
    accuracy_score: float | None = None
    avg_confidence: float | None = None
    avg_latency_ms: float | None = None
    total_cost_usd: float | None = None
    notes: str | None = None
    evaluated_at: datetime


class AIAuditLogRead(BaseModel):
    id: str
    event_type: str
    aggregate_type: str
    aggregate_id: str
    actor: str
    payload: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime
