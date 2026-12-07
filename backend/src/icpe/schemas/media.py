"""Pydantic v2 schemas for CP-05 Media Library and Asset Management."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class MediaAssetRead(BaseModel):
    """Canonical media asset representation with optional short-lived preview URLs."""

    id: str
    tenant_id: str
    site_id: str | None = None
    sha256_original: str
    original_filename: str
    mime_type: str
    byte_size: int
    derived_byte_size: int = 0
    width: int
    height: int
    title: str
    alt_text: str
    caption: str
    category: str
    tags: list[str] = Field(default_factory=list)
    status: str
    error_code: str | None = None
    error_message: str | None = None
    variants: dict[str, Any] = Field(default_factory=dict)
    preview_url: str | None = None
    thumb_url: str | None = None
    usage_count: int = 0
    deduplicated: bool = False
    created_at: datetime
    updated_at: datetime


class MediaAssetListResponse(BaseModel):
    """Paginated tenant-scoped media library list."""

    items: list[MediaAssetRead]
    total: int
    limit: int
    offset: int


class MediaAssetUpdateRequest(BaseModel):
    """Mutable Persian metadata & categorization fields for a media asset."""

    title: str | None = Field(default=None, max_length=255)
    alt_text: str | None = Field(default=None, max_length=512)
    caption: str | None = Field(default=None, max_length=2000)
    category: str | None = Field(default=None, min_length=1, max_length=128)
    tags: list[str] | None = None
