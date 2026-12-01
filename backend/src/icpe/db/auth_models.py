"""Normalized PostgreSQL ORM models for internal authentication and identity (ADR-005)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from icpe.db.base import Base, JSONVariant, TimestampMixin, utcnow
from icpe.db.models import new_id

if TYPE_CHECKING:
    from icpe.db.models import Tenant


class User(Base, TimestampMixin):
    """Internal platform user account."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("usr"))
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    token_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    failed_login_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    password_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("status IN ('active', 'disabled', 'suspended')", name="ck_users_status"),
        CheckConstraint("token_version >= 1", name="ck_users_token_version_pos"),
        CheckConstraint("failed_login_attempts >= 0", name="ck_users_failed_attempts_nonneg"),
        Index("uq_users_email_lower", func.lower(email), unique=True),
        Index("ix_users_status", "status"),
    )

    memberships: Mapped[list[TenantMembership]] = relationship(
        foreign_keys="[TenantMembership.user_id]",
        back_populates="user",
        cascade="all, delete-orphan",
    )
    refresh_tokens: Mapped[list[RefreshToken]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    invitations: Mapped[list[TenantInvitation]] = relationship(
        foreign_keys="[TenantInvitation.user_id]",
        back_populates="user",
        cascade="all, delete-orphan",
    )
    external_identities: Mapped[list[ExternalIdentity]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )


class TenantMembership(Base, TimestampMixin):
    """User-to-tenant authorization membership and role binding."""

    __tablename__ = "tenant_memberships"
    __table_args__ = (
        UniqueConstraint("user_id", "tenant_id", name="uq_tenant_memberships_user_tenant"),
        CheckConstraint(
            "role IN ('owner', 'admin', 'editor', 'viewer')",
            name="ck_tenant_memberships_role",
        ),
        CheckConstraint(
            "status IN ('active', 'invited', 'suspended')",
            name="ck_tenant_memberships_status",
        ),
        Index("ix_tenant_memberships_user_status", "user_id", "status"),
        Index("ix_tenant_memberships_tenant_status_role", "tenant_id", "status", "role"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("mem"))
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    invited_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    user: Mapped[User] = relationship(foreign_keys=[user_id], back_populates="memberships")
    invited_by_user: Mapped[User | None] = relationship(foreign_keys=[invited_by])
    tenant: Mapped[Tenant] = relationship(back_populates="memberships")


class RefreshToken(Base, TimestampMixin):
    """Rotating opaque refresh-token family record bound to a tenant membership."""

    __tablename__ = "refresh_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_refresh_tokens_token_hash"),
        ForeignKeyConstraint(
            ["user_id", "tenant_id"],
            ["tenant_memberships.user_id", "tenant_memberships.tenant_id"],
            ondelete="CASCADE",
            name="fk_refresh_tokens_membership",
        ),
        CheckConstraint(
            "revoke_reason IS NULL OR revoke_reason IN "
            "('rotated', 'logout', 'logout_all', 'password_reset', "
            "'reuse_detected', 'membership_revoked')",
            name="ck_refresh_tokens_revoke_reason",
        ),
        Index("ix_refresh_tokens_family_revoked", "family_id", "revoked_at"),
        Index("ix_refresh_tokens_user_revoked", "user_id", "revoked_at"),
        Index("ix_refresh_tokens_expires_at", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("rt"))
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    family_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_token_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("refresh_tokens.id", ondelete="SET NULL"), nullable=True
    )
    replaced_by_token_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    family_created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    grace_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ip_prefix: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    user: Mapped[User] = relationship(back_populates="refresh_tokens")
    tenant: Mapped[Tenant] = relationship(back_populates="refresh_tokens")
    parent_token: Mapped[RefreshToken | None] = relationship(
        remote_side=[id],
        foreign_keys=[parent_token_id],
    )
    replaced_by_token: Mapped[RefreshToken | None] = relationship(
        primaryjoin="RefreshToken.replaced_by_token_id == remote(RefreshToken.id)",
        foreign_keys=[replaced_by_token_id],
        viewonly=True,
    )
    membership: Mapped[TenantMembership] = relationship(
        primaryjoin=(
            "and_(RefreshToken.user_id == TenantMembership.user_id, "
            "RefreshToken.tenant_id == TenantMembership.tenant_id)"
        ),
        foreign_keys=[user_id, tenant_id],
        viewonly=True,
    )


class TenantInvitation(Base, TimestampMixin):
    """Single-use tenant invitation supporting existing users and new-user onboarding."""

    __tablename__ = "tenant_invitations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("inv"))
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    invited_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "role IN ('owner', 'admin', 'editor', 'viewer')",
            name="ck_tenant_invitations_role",
        ),
        CheckConstraint(
            "user_id IS NOT NULL OR token_hash IS NOT NULL",
            name="ck_tenant_invitations_target_or_token",
        ),
        Index(
            "uq_tenant_invitations_token_hash",
            "token_hash",
            unique=True,
            sqlite_where=text("token_hash IS NOT NULL"),
            postgresql_where=text("token_hash IS NOT NULL"),
        ),
        Index(
            "uq_tenant_invitations_open_email",
            "tenant_id",
            func.lower(email),
            unique=True,
            sqlite_where=text("accepted_at IS NULL"),
            postgresql_where=text("accepted_at IS NULL"),
        ),
    )

    tenant: Mapped[Tenant] = relationship(back_populates="invitations")
    user: Mapped[User | None] = relationship(foreign_keys=[user_id], back_populates="invitations")
    invited_by_user: Mapped[User | None] = relationship(foreign_keys=[invited_by])


class AuthSecurityEvent(Base):
    """Append-only pre-tenant and cross-tenant security telemetry log."""

    __tablename__ = "auth_security_events"
    __table_args__ = (
        Index("ix_auth_sec_events_type_created", "event_type", "created_at"),
        Index("ix_auth_sec_events_tenant_created", "tenant_id", "created_at"),
        Index("ix_auth_sec_events_user_created", "user_id", "created_at"),
        Index("ix_auth_sec_events_email_created", "email_hash", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("asev"))
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    email_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ip_prefix: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), nullable=False
    )


class ExternalIdentity(Base, TimestampMixin):
    """Future external SSO/OIDC subject-to-user mapping."""

    __tablename__ = "external_identities"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "external_subject",
            name="uq_external_identities_provider_subject",
        ),
        UniqueConstraint("user_id", "provider", name="uq_external_identities_user_provider"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("ext"))
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    external_subject: Mapped[str] = mapped_column(String(255), nullable=False)

    user: Mapped[User] = relationship(back_populates="external_identities")
