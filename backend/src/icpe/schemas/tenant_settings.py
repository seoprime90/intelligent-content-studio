"""Frozen Pydantic contracts for CP-06 workspace settings."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from icpe.config import Settings

DefaultLocale = Literal["fa-IR", "en-US"]

VIRTUAL_DEFAULT_WORKSPACE_DISPLAY_NAME: str | None = None
VIRTUAL_DEFAULT_LOCALE: DefaultLocale = "fa-IR"
VIRTUAL_DEFAULT_TONE: str = "professional"
VIRTUAL_DEFAULT_SITE_ID: str | None = None


class TenantSettingsRead(BaseModel):
    """Frozen response contract for GET/PATCH /api/v1/tenants/settings."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    tenant_id: str
    workspace_display_name: str | None = VIRTUAL_DEFAULT_WORKSPACE_DISPLAY_NAME
    default_locale: DefaultLocale = VIRTUAL_DEFAULT_LOCALE
    default_tone: str = VIRTUAL_DEFAULT_TONE
    default_site_id: str | None = VIRTUAL_DEFAULT_SITE_ID
    media_quota_bytes: int = Field(gt=0)
    media_quota_count: int = Field(gt=0)
    updated_at: datetime | None = None

    @classmethod
    def virtual_defaults(
        cls,
        *,
        tenant_id: str,
        settings: Settings,
    ) -> TenantSettingsRead:
        """Return virtual workspace defaults without persisting a database row."""
        return cls(
            tenant_id=tenant_id,
            workspace_display_name=VIRTUAL_DEFAULT_WORKSPACE_DISPLAY_NAME,
            default_locale=VIRTUAL_DEFAULT_LOCALE,
            default_tone=VIRTUAL_DEFAULT_TONE,
            default_site_id=VIRTUAL_DEFAULT_SITE_ID,
            media_quota_bytes=settings.media_tenant_quota_bytes,
            media_quota_count=settings.media_tenant_quota_count,
            updated_at=None,
        )


class TenantSettingsUpdateRequest(BaseModel):
    """Request contract for PATCH /api/v1/tenants/settings (implemented in CP06-PR3)."""

    model_config = ConfigDict(extra="forbid")

    workspace_display_name: str | None = Field(default=None, max_length=120)
    default_locale: DefaultLocale | None = None
    default_tone: str | None = Field(default=None, max_length=32)
    default_site_id: str | None = Field(default=None, max_length=64)

    @field_validator("workspace_display_name")
    @classmethod
    def normalize_workspace_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("default_tone")
    @classmethod
    def validate_default_tone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("default_tone cannot be blank.")
        return cleaned

    @field_validator("default_site_id")
    @classmethod
    def normalize_default_site_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def require_at_least_one_field(self) -> TenantSettingsUpdateRequest:
        if not self.model_fields_set:
            raise ValueError("At least one settings field must be provided.")
        return self
