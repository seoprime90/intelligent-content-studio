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
