"""PostgreSQL repository for internal authentication and session management (AUTH-02)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.auth_models import (
    AuthSecurityEvent,
    RefreshToken,
    TenantInvitation,
    TenantMembership,
    User,
)
from icpe.db.models import Tenant


class AuthRepository:
    """Data-access layer scoped strictly to AUTH-02 auth tables via `get_auth_db()`."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def set_tx_auth_context(
        self,
        *,
        user_id: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        """Bind transaction-local Postgres GUCs (`is_local=true`) before querying `tenants`."""
        if user_id is not None:
            await self._session.execute(
                text("SELECT set_config('app.current_user_id', :uid, true)"),
                {"uid": user_id},
            )
        if tenant_id is not None:
            await self._session.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": tenant_id},
            )

    async def get_user_by_email(self, email: str) -> User | None:
        """Query `users` alone by lowercase email (no `tenants` join prior to GUC bind)."""
        normalized = email.strip().lower()
        res = await self._session.execute(select(User).where(func.lower(User.email) == normalized))
        return res.scalar_one_or_none()

    async def get_user_by_id(self, user_id: str) -> User | None:
        res = await self._session.execute(select(User).where(User.id == user_id))
        return res.scalar_one_or_none()

    async def get_user_by_id_for_update(self, user_id: str) -> User | None:
        res = await self._session.execute(select(User).where(User.id == user_id).with_for_update())
        return res.scalar_one_or_none()

    async def list_active_memberships_with_tenants(
        self, user_id: str
    ) -> list[tuple[TenantMembership, Tenant]]:
        """Return active memberships paired with active tenants (requires `app.current_user_id`)."""
        stmt = (
            select(TenantMembership, Tenant)
            .join(Tenant, Tenant.id == TenantMembership.tenant_id)
            .where(
                TenantMembership.user_id == user_id,
                TenantMembership.status == "active",
                Tenant.status == "active",
            )
            .order_by(TenantMembership.is_default.desc(), TenantMembership.created_at.asc())
        )
        res = await self._session.execute(stmt)
        return [(row[0], row[1]) for row in res.all()]

    async def get_active_membership_with_tenant(
        self, *, user_id: str, tenant_id: str
    ) -> tuple[TenantMembership, Tenant] | None:
        """Return an active user membership + tenant (requires user/tenant GUC bind)."""
        stmt = (
            select(TenantMembership, Tenant)
            .join(Tenant, Tenant.id == TenantMembership.tenant_id)
            .where(
                TenantMembership.user_id == user_id,
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.status == "active",
                Tenant.status == "active",
            )
        )
        res = await self._session.execute(stmt)
        row = res.first()
        if row is None:
            return None
        return row[0], row[1]

    async def get_tenant_by_id(self, tenant_id: str) -> Tenant | None:
        """Fetch tenant row (requires `app.current_tenant_id` or membership GUC already set)."""
        res = await self._session.execute(select(Tenant).where(Tenant.id == tenant_id))
        return res.scalar_one_or_none()

    async def record_failed_login_atomic(
        self, *, user_id: str, now: datetime
    ) -> tuple[int, datetime | None]:
        """Atomically increment `failed_login_attempts` and extend `locked_until` at 5 / 10."""
        next_attempts = User.failed_login_attempts + 1
        lock_5m = now + timedelta(minutes=5)
        lock_30m = now + timedelta(minutes=30)

        candidate_lock = case(
            (next_attempts >= 10, lock_30m),
            (next_attempts >= 5, lock_5m),
            else_=User.locked_until,
        )
        next_locked_until = case(
            (
                User.locked_until.is_not(None) & (User.locked_until > candidate_lock),
                User.locked_until,
            ),
            else_=candidate_lock,
        )

        stmt = (
            update(User)
            .where(User.id == user_id)
            .values(
                failed_login_attempts=next_attempts,
                locked_until=next_locked_until,
            )
            .returning(User.failed_login_attempts, User.locked_until)
        )
        res = await self._session.execute(stmt)
        row = res.one()
        return int(row[0]), row[1]

    async def reset_login_failures(self, *, user_id: str, now: datetime) -> None:
        await self._session.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                failed_login_attempts=0,
                locked_until=None,
                last_login_at=now,
            )
        )

    async def create_refresh_token(
        self,
        *,
        user_id: str,
        tenant_id: str,
        token_hash: str,
        expires_at: datetime,
        now: datetime,
        family_id: str | None = None,
        family_created_at: datetime | None = None,
        parent_token_id: str | None = None,
        ip_prefix: str | None = None,
        user_agent_hash: str | None = None,
    ) -> RefreshToken:
        rt = RefreshToken(
            user_id=user_id,
            tenant_id=tenant_id,
            family_id=family_id or f"fam_{uuid.uuid4().hex[:16]}",
            token_hash=token_hash,
            parent_token_id=parent_token_id,
            family_created_at=family_created_at or now,
            expires_at=expires_at,
            ip_prefix=ip_prefix,
            user_agent_hash=user_agent_hash,
        )
        self._session.add(rt)
        await self._session.flush()
        return rt

    async def get_refresh_token_by_hash_for_update(self, token_hash: str) -> RefreshToken | None:
        """Acquire PostgreSQL `FOR UPDATE` row lock on `refresh_tokens.token_hash`."""
        res = await self._session.execute(
            select(RefreshToken).where(RefreshToken.token_hash == token_hash).with_for_update()
        )
        return res.scalar_one_or_none()

    async def get_refresh_token_by_id(self, token_id: str) -> RefreshToken | None:
        res = await self._session.execute(select(RefreshToken).where(RefreshToken.id == token_id))
        return res.scalar_one_or_none()

    async def rotate_refresh_token(
        self,
        *,
        current_token: RefreshToken,
        new_token_hash: str,
        new_expires_at: datetime,
        now: datetime,
        new_tenant_id: str | None = None,
        ip_prefix: str | None = None,
        user_agent_hash: str | None = None,
    ) -> RefreshToken:
        target_tenant_id = new_tenant_id or current_token.tenant_id
        new_rt = await self.create_refresh_token(
            user_id=current_token.user_id,
            tenant_id=target_tenant_id,
            token_hash=new_token_hash,
            expires_at=new_expires_at,
            now=now,
            family_id=current_token.family_id,
            family_created_at=current_token.family_created_at,
            parent_token_id=current_token.id,
            ip_prefix=ip_prefix,
            user_agent_hash=user_agent_hash,
        )
        current_token.revoked_at = now
        current_token.revoke_reason = "rotated"
        current_token.replaced_by_token_id = new_rt.id
        await self._session.flush()
        return new_rt

    async def mark_refresh_grace_used(self, *, token: RefreshToken, now: datetime) -> None:
        token.grace_used_at = now
        await self._session.flush()

    async def revoke_refresh_family(
        self,
        *,
        family_id: str,
        reason: str,
        now: datetime,
        bump_user_token_version_for: str | None = None,
    ) -> None:
        await self._session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.family_id == family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoke_reason=reason)
        )
        if bump_user_token_version_for is not None:
            await self.bump_token_version(user_id=bump_user_token_version_for)

    async def revoke_all_user_refresh_tokens(
        self, *, user_id: str, reason: str, now: datetime
    ) -> None:
        await self._session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoke_reason=reason)
        )

    async def bump_token_version(self, *, user_id: str) -> int:
        res = await self._session.execute(
            update(User)
            .where(User.id == user_id)
            .values(token_version=User.token_version + 1)
            .returning(User.token_version)
        )
        return int(res.scalar_one())

    async def update_user_password(
        self,
        *,
        user_id: str,
        password_hash: str,
        now: datetime,
    ) -> int:
        res = await self._session.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                password_hash=password_hash,
                password_changed_at=now,
                must_change_password=False,
                token_version=User.token_version + 1,
            )
            .returning(User.token_version)
        )
        return int(res.scalar_one())

    async def get_invitation_by_token_hash_for_update(
        self, token_hash: str
    ) -> TenantInvitation | None:
        res = await self._session.execute(
            select(TenantInvitation)
            .where(TenantInvitation.token_hash == token_hash)
            .with_for_update()
        )
        return res.scalar_one_or_none()

    async def create_invited_user_and_membership(
        self,
        *,
        invitation: TenantInvitation,
        display_name: str,
        password_hash: str,
        now: datetime,
    ) -> tuple[User, TenantMembership]:
        user = User(
            email=invitation.email.strip().lower(),
            display_name=display_name.strip(),
            password_hash=password_hash,
            status="active",
            is_platform_admin=False,
            must_change_password=False,
            token_version=1,
            failed_login_attempts=0,
            password_changed_at=now,
        )
        self._session.add(user)
        await self._session.flush()

        membership = TenantMembership(
            user_id=user.id,
            tenant_id=invitation.tenant_id,
            role=invitation.role,
            status="active",
            is_default=True,
            invited_by=invitation.invited_by,
        )
        self._session.add(membership)

        invitation.user_id = user.id
        invitation.accepted_at = now
        await self._session.flush()
        return user, membership

    async def add_security_event(
        self,
        *,
        event_type: str,
        tenant_id: str | None = None,
        user_id: str | None = None,
        email_hash: str | None = None,
        ip_prefix: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuthSecurityEvent:
        event = AuthSecurityEvent(
            event_type=event_type,
            tenant_id=tenant_id,
            user_id=user_id,
            email_hash=email_hash,
            ip_prefix=ip_prefix,
            details_json=details or {},
        )
        self._session.add(event)
        await self._session.flush()
        return event

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()
