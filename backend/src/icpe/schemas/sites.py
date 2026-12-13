"""Site and Integration API schemas (credentials never returned in plaintext)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

IntegrationProvider = Literal["wordpress", "rankmath", "gsc", "volume_provider"]
IntegrationStatus = Literal["not_connected", "connected", "unavailable", "error"]
SiteStatus = Literal["active", "inactive"]


class SiteIntegrationRead(BaseModel):
    id: str
    site_id: str
    tenant_id: str
    provider: IntegrationProvider
    status: IntegrationStatus
    config_summary: dict[str, Any] = Field(default_factory=dict)
    has_credentials: bool = False
    last_checked_at: datetime | None = None
    last_error: str | None = None


class SiteCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    domain: str = Field(min_length=3, max_length=255)
    base_url: str | None = None
    cms_type: str = "wordpress"
    language: str = "fa"

    @field_validator("domain")
    @classmethod
    def normalize_domain(cls, v: str) -> str:
        cleaned = v.strip().lower().removeprefix("https://").removeprefix("http://").strip("/")
        if "/" in cleaned:
            cleaned = cleaned.split("/", 1)[0]
        return cleaned


class SiteUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    domain: str | None = Field(default=None, min_length=3, max_length=255)
    base_url: str | None = None
    status: SiteStatus | None = None
    language: str | None = None


class SiteRead(BaseModel):
    site_id: str
    tenant_id: str
    name: str
    domain: str
    base_url: str
    cms_type: str
    language: str
    status: SiteStatus
    last_sync_at: datetime | None = None
    integrations: list[SiteIntegrationRead] = Field(default_factory=list)


class WordPressIntegrationConfig(BaseModel):
    base_url: str | None = None
    username: str = Field(min_length=1, max_length=200)
    app_password: str | None = Field(
        default=None,
        description="WordPress Application Password. Encrypted at rest; never returned.",
    )
    include_drafts: bool = False
    verify_ssl: bool = True


class GscIntegrationConfig(BaseModel):
    property_uri: str = Field(
        min_length=3,
        max_length=500,
        description="e.g. sc-domain:example.com or https://example.com/",
    )
    service_account_json: dict[str, Any] | None = Field(
        default=None,
        description="Google Service Account JSON object. Encrypted at rest; never returned.",
    )
    default_days: int = Field(default=28, ge=1, le=490)


class RankMathIntegrationConfig(BaseModel):
    use_rest_meta: bool = True
    use_get_head_fallback: bool = True
