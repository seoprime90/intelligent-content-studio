"""Pydantic v2 schemas for CP-05 Media Library and Asset Management."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class WordPressMediaMappingRead(BaseModel):
    """Per-site WordPress Media Library mapping for a canonical media asset."""

    id: str
    tenant_id: str
    site_id: str
    media_asset_id: str
    wp_media_object_id: str | None = None
    sha256_uploaded: str
    wp_media_id: str | None = None
    wp_source_url: str | None = None
    wp_mime_type: str | None = None
    sync_status: str
    last_error: str | None = None
    last_synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class WordPressMediaSyncJobRead(BaseModel):
    """WordPress media upload job state."""

    id: str
    tenant_id: str
    site_id: str
    media_asset_id: str
    status: str
    worker_id: str | None = None
    fencing_token: int
    lease_expires_at: datetime | None = None
    attempt_count: int
    max_attempts: int
    next_retry_at: datetime | None = None
    approved_by: str | None = None
    approved_at: datetime | None = None
    wp_media_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class WordPressMediaResolveRequest(BaseModel):
    """Manual recovery action for a `requires_attention` WordPress media mapping."""

    action: Literal["attach_existing", "confirm_no_remote_media"]
    wp_media_id: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=1000)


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
    wordpress_mappings: list[WordPressMediaMappingRead] = Field(default_factory=list)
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
