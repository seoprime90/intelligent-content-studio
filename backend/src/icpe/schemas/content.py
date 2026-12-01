"""Content inventory & Rank Math metadata schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class ContentPageRead(BaseModel):
    id: str
    site_id: str
    tenant_id: str
    external_id: str
    content_type: str
    wp_status: str
    url: str
    canonical_url: str | None = None
    slug: str
    title: str
    meta_description: str | None = None
    excerpt: str | None = None
    categories: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    published_at: datetime | None = None
    modified_at: datetime | None = None
    focus_keyword: str | None = None
    rank_math_meta: dict[str, Any] = Field(default_factory=dict)
    rankmath_source: str = "none"
    gsc_clicks: int | None = None
    gsc_impressions: int | None = None
    primary_keyword_id: str | None = None
    primary_keyword: str | None = None
    last_synced_at: datetime
