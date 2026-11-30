"""Keywords, M2M page mappings, and GSC historical metrics schemas."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from icpe.schemas.common import SearchVolumeRead

KeywordStatus = Literal["tracked", "new", "ignored"]
KeywordRole = Literal["primary", "secondary"]
ReviewStatus = Literal["suggested", "approved", "rejected"]


class GscMetricsSummary(BaseModel):
    clicks: int
    impressions: int
    ctr: float
    position: float
    period_start: date | None = None
    period_end: date | None = None


class PageKeywordLinkRead(BaseModel):
    id: str
    page_id: str
    page_title: str
    page_url: str
    keyword_id: str
    keyword: str
    role: KeywordRole
    source: str
    confidence: float
    review_status: ReviewStatus
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None


class KeywordRead(BaseModel):
    id: str
    site_id: str
    tenant_id: str
    keyword: str
    normalized_keyword: str
    source_name: str
    status: KeywordStatus
    cluster_id: str | None = None
    cluster_name: str | None = None
    intent: str | None = None
    opportunity_score: float
    opportunity_breakdown: dict[str, float] = Field(default_factory=dict)
    gsc: GscMetricsSummary | None = None
    # Explicitly NULL unless supplied by a real external search volume provider
    search_volume: SearchVolumeRead | None = None
    mappings: list[PageKeywordLinkRead] = Field(default_factory=list)


class KeywordCreate(BaseModel):
    keyword: str = Field(min_length=1, max_length=400)
    source_name: str = "manual"
    status: KeywordStatus = "tracked"


class KeywordStatusUpdate(BaseModel):
    status: KeywordStatus


class PageKeywordAssignRequest(BaseModel):
    page_id: str
    keyword_id: str
    role: KeywordRole = "secondary"
    source: str = "manual"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    review_status: ReviewStatus = "approved"
    replace_existing_primary: bool = False


class PageKeywordReviewRequest(BaseModel):
    review_status: ReviewStatus
    role: KeywordRole | None = None


class KeywordMetricPointRead(BaseModel):
    metric_date: date
    period_start: date
    period_end: date
    page_id: str | None = None
    clicks: int
    impressions: int
    ctr: float
    avg_position: float
    source: str
