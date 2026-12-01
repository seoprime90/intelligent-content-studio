"""Search intent, topic clustering, analysis, recommendations, and sync schemas."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

SearchIntentLiteral = Literal["informational", "commercial", "transactional", "navigational"]
ReviewStateLiteral = Literal["suggested", "approved", "overridden"]
ClusterStatusLiteral = Literal["suggested", "approved", "rejected"]


class IntentClassificationRead(BaseModel):
    id: str
    site_id: str
    tenant_id: str
    target_type: Literal["keyword", "content"]
    target_id: str
    target_label: str
    suggested: SearchIntentLiteral
    confidence: float
    explanation: str
    evidence: list[str]
    source_type: str
    review: ReviewStateLiteral
    final_intent: SearchIntentLiteral
    override_note: str | None = None


class IntentBulkApproveRequest(BaseModel):
    ids: list[str] = Field(min_length=1)


class IntentOverrideRequest(BaseModel):
    intent: SearchIntentLiteral
    note: str = Field(min_length=1, max_length=1000)


class TopicClusterRead(BaseModel):
    id: str
    site_id: str
    tenant_id: str
    name: str
    primary_topic: str
    keyword_ids: list[str]
    confidence: float
    status: ClusterStatusLiteral
    version: int
    source_type: str


class ClusterHistoryRead(BaseModel):
    version: int
    site_id: str
    tenant_id: str
    action: str
    summary: str
    actor: str
    at: datetime


class ClusterWorkspaceRead(BaseModel):
    version: int
    clusters: list[TopicClusterRead]
    history: list[ClusterHistoryRead]


class ClusterCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    primary_topic: str = ""


class ClusterEditRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    primary_topic: str = ""


class ClusterStatusRequest(BaseModel):
    status: ClusterStatusLiteral


class ClusterMoveKeywordRequest(BaseModel):
    keyword_id: str
    to_cluster_id: str


class ClusterMergeRequest(BaseModel):
    cluster_ids: list[str] = Field(min_length=2)
    name: str = Field(min_length=1, max_length=255)


class ClusterSplitRequest(BaseModel):
    keyword_ids: list[str] = Field(min_length=1)
    name: str = Field(min_length=1, max_length=255)


class SyncTriggerRequest(BaseModel):
    job_type: Literal["wordpress_inventory", "gsc_performance", "full_sync"] = "full_sync"
    period_start: date | None = None
    period_end: date | None = None


class SyncHistoryRead(BaseModel):
    id: str
    provider: str
    action: str
    status: str
    records_read: int
    records_written: int
    details: dict[str, Any] = Field(default_factory=dict)
    recorded_at: datetime


class SyncJobRead(BaseModel):
    id: str
    site_id: str
    tenant_id: str
    job_type: str
    status: str
    period_start: date | None = None
    period_end: date | None = None
    triggered_by: str
    items_discovered: int
    items_upserted: int
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    history: list[SyncHistoryRead] = Field(default_factory=list)


class AnalysisResultRead(BaseModel):
    id: str
    site_id: str
    tenant_id: str
    analysis_type: str
    subject_type: str
    subject_id: str
    severity: str
    score: float
    title: str
    summary: str
    evidence: dict[str, Any]
    source_basis: str
    created_at: datetime


class RecommendationRead(BaseModel):
    id: str
    site_id: str
    tenant_id: str
    rec_type: str
    target_keyword_id: str | None = None
    target_page_id: str | None = None
    title: str
    rationale: str
    suggested_action: dict[str, Any]
    origin: str
    confidence: float
    approval_status: str
    approved_by: str | None = None
    approved_at: datetime | None = None
    decision_note: str | None = None
    created_at: datetime


class RecommendationDecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str | None = None


class DomainEventRead(BaseModel):
    id: str
    site_id: str | None = None
    tenant_id: str
    event_type: str
    aggregate_type: str
    aggregate_id: str
    payload: dict[str, Any]
    actor: str
    occurred_at: datetime


class SiteDashboardSummaryRead(BaseModel):
    site_id: str
    tenant_id: str
    kpis: dict[str, int]
    trend: list[dict[str, Any]]
    recent_syncs: list[SyncJobRead]
    top_opportunities: list[RecommendationRead]
