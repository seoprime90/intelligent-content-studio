"""Tenant member and invitation API schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from icpe.security.passwords import PASSWORD_CREATE_MIN_LENGTH, PASSWORD_MAX_LENGTH

TenantRole = Literal["owner", "admin", "editor", "viewer"]
MemberStatusUpdate = Literal["active", "suspended"]


def _normalize_email(value: str) -> str:
    normalized = value.strip().lower()
    if not normalized or "@" not in normalized:
        raise ValueError("Valid email address is required.")
    return normalized


class TenantMemberProvisionRequest(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=200)
    role: TenantRole
    initial_password: SecretStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return _normalize_email(value)

    @field_validator("display_name")
    @classmethod
    def normalize_display_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Display name cannot be blank.")
        return cleaned

    @field_validator("initial_password")
    @classmethod
    def validate_initial_password(cls, value: SecretStr) -> SecretStr:
        password = value.get_secret_value()
        if not PASSWORD_CREATE_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
            raise ValueError(
                f"Password must be between {PASSWORD_CREATE_MIN_LENGTH} and "
                f"{PASSWORD_MAX_LENGTH} characters."
            )
        return value


class TenantMemberUpdateRequest(BaseModel):
    role: TenantRole | None = None
    status: MemberStatusUpdate | None = None

    @model_validator(mode="after")
    def require_update(self) -> TenantMemberUpdateRequest:
        if self.role is None and self.status is None:
            raise ValueError("At least one non-null field must be provided.")
        return self


class TenantMemberRead(BaseModel):
    user_id: str
    email: str
    display_name: str
    role: TenantRole
    status: Literal["active", "invited", "suspended"]
    user_status: str
    is_default: bool
    invited_by: str | None
    last_login_at: datetime | None
    created_at: datetime


class TenantInvitationCreateRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: TenantRole

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return _normalize_email(value)


class TenantInvitationRead(BaseModel):
    id: str
    tenant_id: str
    email: str
    role: TenantRole
    kind: Literal["existing_user", "new_user"]
    invited_by: str | None
    expires_at: datetime
    accepted_at: datetime | None
    created_at: datetime


class TenantInvitationCreateResponse(BaseModel):
    invitation: TenantInvitationRead
    one_time_invite_token: str | None = None


class PendingInvitationRead(BaseModel):
    id: str
    tenant_id: str
    tenant_name: str
    role: TenantRole
    invited_by: str | None
    expires_at: datetime
    created_at: datetime


class ExistingInvitationAcceptResponse(BaseModel):
    tenant_id: str
    tenant_name: str
    role: TenantRole
    status: Literal["active"]
