"""Pydantic v2 schemas for internal authentication and session management (AUTH-02)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from icpe.security.passwords import (
    PASSWORD_CREATE_MIN_LENGTH,
    PASSWORD_MAX_LENGTH,
    PASSWORD_VERIFY_MIN_LENGTH,
)


class LoginRequest(BaseModel):
    """Credentials payload for POST /api/v1/auth/login.

    Allows `1..128` character verification passwords so previously established
    passwords shorter than 12 characters can still authenticate while blocking
    oversized hashing DoS payloads.
    """

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=PASSWORD_VERIFY_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)
    tenant_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not normalized or "@" not in normalized:
            raise ValueError("Valid email address is required.")
        return normalized


class SwitchTenantRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=64)

    @field_validator("tenant_id")
    @classmethod
    def strip_tenant_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("tenant_id cannot be blank.")
        return cleaned


class PasswordChangeRequest(BaseModel):
    """Payload for POST /api/v1/auth/password/change.

    `current_password` accepts `1..128` chars (for verifying legacy passwords), while
    `new_password` requires `12..128` chars.
    """

    current_password: str = Field(
        min_length=PASSWORD_VERIFY_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH
    )
    new_password: str = Field(min_length=PASSWORD_CREATE_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)


class InvitationAcceptRequest(BaseModel):
    """Payload for new-user invitation redemption at POST /api/v1/auth/invitations/accept."""

    token: str = Field(min_length=1, max_length=512)
    display_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=PASSWORD_CREATE_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)

    @field_validator("token", "display_name")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned


class AuthUserRead(BaseModel):
    """Authenticated user profile DTO (never exposes password_hash or lockout fields)."""

    id: str
    email: str
    display_name: str
    status: str
    must_change_password: bool
    is_platform_admin: bool
    last_login_at: datetime | None = None


class AuthTenantSummary(BaseModel):
    """Active tenant and role binding summary for the signed-in user."""

    id: str
    name: str
    role: str
    status: str
    is_default: bool


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    csrf_token: str
    user: AuthUserRead
    active_tenant: AuthTenantSummary
    memberships: list[AuthTenantSummary]


class RefreshResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    csrf_token: str


class SwitchTenantResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    csrf_token: str
    active_tenant: AuthTenantSummary


class AuthMeResponse(BaseModel):
    user: AuthUserRead
    active_tenant: AuthTenantSummary
    memberships: list[AuthTenantSummary]


class InvitationAcceptResponse(BaseModel):
    user: AuthUserRead
    tenant_id: str
    role: str
