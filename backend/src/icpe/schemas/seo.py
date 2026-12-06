"""Schemas for CP-03 SEO Enrichment, validation, JSON-LD schema, and Rank Math handoff."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from icpe.schemas.projects import CostBasis

SeoEnrichmentStatus = Literal["draft", "pending_approval", "approved", "rejected"]
LinkOrigin = Literal["deterministic", "ai_suggested", "curated", "manual"]
LinkApprovalStatus = Literal["auto_approved", "pending", "approved", "rejected"]
ValidationCheckStatus = Literal["pass", "warn", "fail"]


class RobotsDirective(BaseModel):
    index: bool = True
    follow: bool = True


class InternalLinkItem(BaseModel):
    target_page_id: str | None = None
    target_url: str = Field(min_length=1, max_length=1000)
    target_title: str = Field(min_length=1, max_length=400)
    anchor_text: str = Field(min_length=1, max_length=300)
    origin: LinkOrigin = "deterministic"
    approval_status: LinkApprovalStatus = "auto_approved"
    matched_keyword: str | None = None


class ExternalLinkItem(BaseModel):
    url: str = Field(min_length=1, max_length=1000)
    domain: str = Field(min_length=1, max_length=255)
    anchor_text: str = Field(min_length=1, max_length=300)
    title: str | None = Field(default=None, max_length=400)
    origin: LinkOrigin = "curated"
    is_trusted_source: bool = False
    approval_status: LinkApprovalStatus = "pending"


class SeoValidationCheck(BaseModel):
    code: str
    label: str
    status: ValidationCheckStatus
    score_awarded: int = Field(ge=0)
    max_score: int = Field(gt=0)
    message: str


class SeoValidationReport(BaseModel):
    score: int = Field(ge=0, le=100)
    passed: bool
    checks: list[SeoValidationCheck]


class TrustedExternalSourceCreate(BaseModel):
    domain: str = Field(min_length=3, max_length=255)
    label: str = Field(min_length=1, max_length=255)
    category: str = Field(default="general", min_length=1, max_length=64)
    language: str = Field(default="fa", min_length=2, max_length=16)


class TrustedExternalSourceRead(BaseModel):
    id: str
    tenant_id: str
    site_id: str | None = None
    domain: str
    label: str
    category: str
    language: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class ArticleSeoEnrichmentRead(BaseModel):
    id: str
    project_id: str
    site_id: str
    tenant_id: str
    article_id: str
    version: int
    status: SeoEnrichmentStatus
    ready_for_handoff: bool
    seo_title: str
    meta_description: str
    slug: str
    canonical_url: str | None = None
    robots: RobotsDirective
    focus_keyword: str
    secondary_keywords: list[str]
    internal_links: list[InternalLinkItem]
    external_links: list[ExternalLinkItem]
    structured_data: dict[str, Any]
    rank_math_payload: dict[str, Any]
    seo_score: int
    validation_results: list[SeoValidationCheck]
    validation_passed: bool
    ai_provider_name: str | None = None
    ai_model_key: str | None = None
    ai_correlation_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    measured_cost_usd: float | None = None
    estimated_cost_usd: float | None = None
    cost_basis: CostBasis = "unknown"
    submitted_by: str | None = None
    submitted_at: datetime | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    decision_note: str | None = None
    created_at: datetime
    updated_at: datetime


class SeoGenerateRequest(BaseModel):
    include_ai_links: bool = True
    custom_focus_keyword: str | None = Field(default=None, max_length=300)


class SeoEnrichmentUpdateRequest(BaseModel):
    seo_title: str = Field(min_length=1, max_length=400)
    meta_description: str = Field(default="", max_length=1000)
    slug: str = Field(min_length=1, max_length=255)
    canonical_url: str | None = Field(default=None, max_length=1000)
    robots: RobotsDirective = Field(default_factory=RobotsDirective)
    focus_keyword: str = Field(default="", max_length=300)
    secondary_keywords: list[str] = Field(default_factory=list, max_length=25)
    internal_links: list[InternalLinkItem] | None = None
    external_links: list[ExternalLinkItem] | None = None
    faq_items: list[dict[str, str]] | None = None


class LinkSuggestionsRequest(BaseModel):
    max_suggestions: int = Field(default=5, ge=1, le=15)


class LinkDecisionItem(BaseModel):
    link_type: Literal["internal", "external"]
    target_url: str = Field(min_length=1, max_length=1000)
    decision: Literal["approved", "rejected"]


class SeoLinkDecisionsRequest(BaseModel):
    decisions: list[LinkDecisionItem] = Field(min_length=1, max_length=50)


class SeoDecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str | None = Field(default=None, max_length=1000)


class GeneratedSeoMetadataPayload(BaseModel):
    seo_title: str = Field(min_length=1, max_length=400)
    meta_description: str = Field(min_length=1, max_length=1000)
    slug: str = Field(min_length=1, max_length=255)
    focus_keyword: str = Field(min_length=1, max_length=300)
    secondary_keywords: list[str] = Field(default_factory=list, max_length=25)


class AiInternalLinkSuggestionPayload(BaseModel):
    target_page_id: str = Field(min_length=1, max_length=64)
    anchor_text: str = Field(min_length=1, max_length=300)


class AiInternalLinksListPayload(BaseModel):
    suggestions: list[AiInternalLinkSuggestionPayload] = Field(default_factory=list, max_length=15)


class AiExternalLinkSuggestionPayload(BaseModel):
    url: str = Field(min_length=1, max_length=1000)
    anchor_text: str = Field(min_length=1, max_length=300)
    title: str | None = Field(default=None, max_length=400)


class AiExternalLinksListPayload(BaseModel):
    suggestions: list[AiExternalLinkSuggestionPayload] = Field(default_factory=list, max_length=15)
