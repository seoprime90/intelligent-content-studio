"""Pydantic v2 schemas for WordPress connection testing and capability discovery."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class WordPressConnectionTestResponse(BaseModel):
    """Result of a read-only SSRF-guarded WordPress connection test."""

    ok: bool
    provider: str = "wordpress"
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class WordPressCapabilityRead(BaseModel):
    """Persisted read-only WordPress & Rank Math capabilities for a site."""

    id: str
    tenant_id: str
    site_id: str
    wp_version: str | None = None
    rest_api_available: bool = False
    gutenberg_supported: bool = False
    post_types: list[dict[str, Any]] = Field(default_factory=list)
    categories: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[dict[str, Any]] = Field(default_factory=list)
    media_upload_supported: bool = False
    rankmath_detected: bool = False
    rankmath_advertised_mode: Literal["rest_meta", "rankmath_api", "none"] = "none"
    rankmath_write_verified: bool = False
    icpe_correlation_meta_advertised: bool = False
    icpe_correlation_meta_verified: bool = False
    discovered_at: datetime | None = None
    updated_at: datetime


class WordPressPreflightIssue(BaseModel):
    """Structured blocking error or non-blocking warning from WordPress preflight."""

    code: str
    message: str
    field: str | None = None


class WordPressPreflightReport(BaseModel):
    """Deterministic CP04-PR2 preflight validation report for a ContentProject."""

    ok: bool
    project_id: str
    site_id: str
    tenant_id: str
    article_id: str | None = None
    article_version: int | None = None
    seo_enrichment_id: str | None = None
    seo_version: int | None = None
    language: str
    block_count: int = 0
    word_count: int = 0
    serialized_html_preview: str = ""
    blocking_errors: list[WordPressPreflightIssue] = Field(default_factory=list)
    warnings: list[WordPressPreflightIssue] = Field(default_factory=list)


class WordPressDraftCreateRequest(BaseModel):
    """Human-approved request to enqueue idempotent draft-only WordPress creation."""

    confirm_draft_only: bool
    wp_post_type: str = Field(default="post", min_length=1, max_length=64)


class WordPressDraftUpdateRequest(BaseModel):
    """Human-approved request to enqueue an update to an existing WordPress draft."""

    expected_wp_post_id: str = Field(min_length=1, max_length=64)
    confirm_draft_only: bool
    wp_post_type: str = Field(default="post", min_length=1, max_length=64)


class WordPressJobResolveRequest(BaseModel):
    """Manual recovery action for a job in `requires_attention`."""

    action: Literal["attach_existing", "confirm_no_remote_draft"]
    wp_post_id: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=500)


class WordPressPostMappingRead(BaseModel):
    """Persisted 1:1 mapping between an ICPE project and a WordPress post."""

    id: str
    tenant_id: str
    site_id: str
    project_id: str
    article_id: str
    article_version: int
    seo_enrichment_id: str
    seo_version: int
    wp_post_id: str
    wp_post_type: str
    requested_status: Literal["draft"] = "draft"
    remote_status: str | None = None
    remote_modified_gmt: str | None = None
    wp_edit_url: str | None = None
    wp_preview_url: str | None = None
    sync_status: str
    seo_sync_error: str | None = None
    last_synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class WordPressSyncEventRead(BaseModel):
    """Append-only audit event for a WordPress sync job."""

    id: str
    tenant_id: str
    job_id: str
    step: str
    status: str
    details_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class WordPressSyncJobRead(BaseModel):
    """WordPress draft sync job status and audit trail."""

    id: str
    tenant_id: str
    site_id: str
    project_id: str
    article_id: str
    article_version: int
    seo_enrichment_id: str
    seo_version: int
    idempotency_key: str
    job_type: str
    requested_status: Literal["draft"] = "draft"
    status: str
    worker_id: str | None = None
    fencing_token: int
    lease_expires_at: datetime | None = None
    attempt_count: int
    max_attempts: int
    next_retry_at: datetime | None = None
    approved_by: str | None = None
    approved_at: datetime | None = None
    wp_post_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    events: list[WordPressSyncEventRead] = Field(default_factory=list)
