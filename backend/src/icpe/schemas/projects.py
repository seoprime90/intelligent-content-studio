"""Schemas for CP-01 Content Projects and AI-generated Content Briefs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ProjectStatus = Literal["draft", "brief_generated", "in_review", "approved", "rejected"]
BriefStatus = Literal["draft", "pending_approval", "approved", "rejected"]
CostBasis = Literal["measured", "estimated", "unknown"]
BriefDecision = Literal["approved", "rejected"]


class BriefOutlineItem(BaseModel):
    level: Literal["h2", "h3"] = "h2"
    heading: str = Field(min_length=1, max_length=300)
    notes: str = Field(default="", max_length=1000)


class BriefInternalLinkCandidate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    url: str = Field(default="", max_length=500)
    anchor_hint: str = Field(default="", max_length=300)


class BriefContentSchema(BaseModel):
    search_goal: str = Field(min_length=1, max_length=1000)
    search_intent: str = Field(min_length=1, max_length=120)
    target_audience: str = Field(min_length=1, max_length=500)
    language: str = Field(default="fa", min_length=2, max_length=16)
    suggested_title: str = Field(min_length=1, max_length=400)
    seo_title: str = Field(min_length=1, max_length=300)
    meta_description: str = Field(min_length=1, max_length=500)
    outline: list[BriefOutlineItem] = Field(min_length=1)
    questions_to_answer: list[str] = Field(default_factory=list)
    entities_and_terms: list[str] = Field(default_factory=list)
    internal_link_candidates: list[BriefInternalLinkCandidate] = Field(default_factory=list)
    sources_and_references: list[str] = Field(default_factory=list)
    tone_and_style: str = Field(min_length=1, max_length=300)
    suggested_word_count: int = Field(ge=100, le=30000)


class ContentProjectCreate(BaseModel):
    site_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=400)
    slug: str | None = Field(default=None, max_length=255)
    language: str = Field(default="fa", min_length=2, max_length=16)
    keyword_ids: list[str] = Field(min_length=1, max_length=50)
    primary_keyword_id: str | None = None


class ContentProjectKeywordRead(BaseModel):
    id: str
    keyword_id: str
    keyword: str
    role: Literal["primary", "secondary"]


class ContentBriefRead(BaseModel):
    id: str
    project_id: str
    site_id: str
    tenant_id: str
    version: int
    status: BriefStatus
    eligible_for_production: bool
    brief: BriefContentSchema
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


class BriefUpdateRequest(BaseModel):
    brief: BriefContentSchema


class BriefDecisionRequest(BaseModel):
    decision: BriefDecision
    note: str | None = Field(default=None, max_length=1000)


class ContentProjectRead(BaseModel):
    id: str
    site_id: str
    tenant_id: str
    title: str
    slug: str | None = None
    status: ProjectStatus
    language: str
    created_by: str | None = None
    approved_brief_id: str | None = None
    approved_article_id: str | None = None
    keywords: list[ContentProjectKeywordRead] = Field(default_factory=list)
    latest_brief: ContentBriefRead | None = None
    created_at: datetime
    updated_at: datetime


class ContentProjectDetailRead(ContentProjectRead):
    briefs: list[ContentBriefRead] = Field(default_factory=list)
