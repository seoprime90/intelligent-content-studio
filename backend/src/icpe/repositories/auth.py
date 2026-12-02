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

    async def acquire_tenant_bootstrap_lock(self, tenant_id: str) -> None:
        if self._session.get_bind().dialect.name == "postgresql":
            await self._session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {"lock_key": f"icpe_bootstrap_tenant:{tenant_id}"},
            )

    async def get_tenant_for_update(self, tenant_id: str) -> Tenant | None:
        result = await self._session.execute(
            select(Tenant).where(Tenant.id == tenant_id).with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_user_by_email_for_update(self, email: str) -> User | None:
        result = await self._session.execute(
            select(User).where(func.lower(User.email) == email.strip().lower()).with_for_update()
        )
        return result.scalar_one_or_none()

    async def list_tenant_memberships_for_update(self, tenant_id: str) -> list[TenantMembership]:
        result = await self._session.execute(
            select(TenantMembership)
            .where(TenantMembership.tenant_id == tenant_id)
            .order_by(TenantMembership.id)
            .with_for_update()
        )
        return list(result.scalars().all())

    async def list_user_memberships_for_update(self, user_id: str) -> list[TenantMembership]:
        result = await self._session.execute(
            select(TenantMembership)
            .where(TenantMembership.user_id == user_id)
            .order_by(TenantMembership.id)
            .with_for_update()
        )
        return list(result.scalars().all())

    async def list_user_memberships(self, user_id: str) -> list[TenantMembership]:
        result = await self._session.execute(
            select(TenantMembership)
            .where(TenantMembership.user_id == user_id)
            .order_by(TenantMembership.created_at.asc(), TenantMembership.id.asc())
        )
        return list(result.scalars().all())

    async def create_tenant_and_owner(
        self,
        *,
        tenant_id: str,
        tenant_name: str,
        email: str,
        display_name: str,
        password_hash: str,
        now: datetime,
    ) -> tuple[Tenant, User, TenantMembership]:
        tenant = Tenant(id=tenant_id, name=tenant_name, status="active")
        user = User(
            email=email.strip().lower(),
            display_name=display_name.strip(),
            password_hash=password_hash,
            status="active",
            must_change_password=False,
            token_version=1,
            password_changed_at=now,
        )
        self._session.add_all([tenant, user])
        await self._session.flush()
        membership = TenantMembership(
            tenant_id=tenant_id, user_id=user.id, role="owner", status="active", is_default=True
        )
        self._session.add(membership)
        await self._session.flush()
        return tenant, user, membership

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

    async def list_tenant_members(
        self, tenant_id: str, *, status_filter: str | None = None, limit: int = 200
    ) -> list[tuple[TenantMembership, User]]:
        stmt = (
            select(TenantMembership, User)
            .join(User, User.id == TenantMembership.user_id)
            .where(TenantMembership.tenant_id == tenant_id)
        )
        if status_filter is not None:
            stmt = stmt.where(TenantMembership.status == status_filter)
        result = await self._session.execute(
            stmt.order_by(TenantMembership.created_at.asc()).limit(limit)
        )
        return [(row[0], row[1]) for row in result.all()]

    async def create_provisioned_user_and_membership(
        self,
        *,
        email: str,
        display_name: str,
        password_hash: str,
        tenant_id: str,
        role: str,
        invited_by: str,
    ) -> tuple[User, TenantMembership]:
        user = User(
            email=email.strip().lower(),
            display_name=display_name.strip(),
            password_hash=password_hash,
            status="active",
            must_change_password=True,
            token_version=1,
        )
        self._session.add(user)
        await self._session.flush()
        membership = TenantMembership(
            user_id=user.id,
            tenant_id=tenant_id,
            role=role,
            status="active",
            is_default=True,
            invited_by=invited_by,
        )
        self._session.add(membership)
        await self._session.flush()
        return user, membership

    async def get_tenant_membership_for_update(
        self, tenant_id: str, user_id: str
    ) -> TenantMembership | None:
        result = await self._session.execute(
            select(TenantMembership)
            .where(TenantMembership.tenant_id == tenant_id, TenantMembership.user_id == user_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def create_existing_user_invitation_membership(
        self, *, tenant_id: str, user_id: str, role: str, invited_by: str
    ) -> TenantMembership:
        membership = TenantMembership(
            tenant_id=tenant_id,
            user_id=user_id,
            role=role,
            status="invited",
            is_default=False,
            invited_by=invited_by,
        )
        self._session.add(membership)
        await self._session.flush()
        return membership

    async def has_default_membership(self, user_id: str) -> bool:
        result = await self._session.execute(
            select(TenantMembership.id)
            .where(TenantMembership.user_id == user_id, TenantMembership.is_default.is_(True))
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def create_tenant_invitation(
        self,
        *,
        tenant_id: str,
        user_id: str | None,
        email: str,
        role: str,
        token_hash: str | None,
        invited_by: str,
        expires_at: datetime,
    ) -> TenantInvitation:
        invitation = TenantInvitation(
            tenant_id=tenant_id,
            user_id=user_id,
            email=email.strip().lower(),
            role=role,
            token_hash=token_hash,
            invited_by=invited_by,
            expires_at=expires_at,
        )
        self._session.add(invitation)
        await self._session.flush()
        return invitation

    async def promote_invited_membership(
        self, membership: TenantMembership, *, is_default: bool
    ) -> None:
        membership.status = "active"
        membership.is_default = is_default
        await self._session.flush()

    async def get_tenant_membership_by_user_for_update(
        self, tenant_id: str, user_id: str
    ) -> tuple[TenantMembership, User] | None:
        result = await self._session.execute(
            select(TenantMembership, User)
            .join(User, User.id == TenantMembership.user_id)
            .where(TenantMembership.tenant_id == tenant_id, TenantMembership.user_id == user_id)
            .with_for_update(of=TenantMembership)
        )
        row = result.first()
        return (row[0], row[1]) if row is not None else None

    async def lock_active_tenant_owners(self, tenant_id: str) -> list[TenantMembership]:
        result = await self._session.execute(
            select(TenantMembership)
            .where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.status == "active",
                TenantMembership.role == "owner",
            )
            .order_by(TenantMembership.id)
            .with_for_update()
        )
        return list(result.scalars().all())

    async def lock_tenant_for_update(self, tenant_id: str) -> None:
        await self._session.execute(
            select(Tenant.id).where(Tenant.id == tenant_id).with_for_update()
        )

    async def revoke_tenant_user_refresh_tokens(
        self, *, user_id: str, tenant_id: str, reason: str, now: datetime
    ) -> None:
        await self._session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.tenant_id == tenant_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoke_reason=reason)
        )

    async def delete_membership_and_promote_default(self, membership: TenantMembership) -> None:
        user_id, was_default = membership.user_id, membership.is_default
        await self._session.delete(membership)
        await self._session.flush()
        if was_default:
            result = await self._session.execute(
                select(TenantMembership)
                .where(TenantMembership.user_id == user_id, TenantMembership.status == "active")
                .order_by(TenantMembership.created_at.asc(), TenantMembership.id.asc())
                .limit(1)
            )
            candidate = result.scalar_one_or_none()
            if candidate is not None:
                candidate.is_default = True

    async def list_tenant_invitations(
        self, tenant_id: str, *, include_expired: bool = False, now: datetime
    ) -> list[TenantInvitation]:
        stmt = select(TenantInvitation).where(TenantInvitation.tenant_id == tenant_id)
        if not include_expired:
            stmt = stmt.where(TenantInvitation.expires_at > now)
        result = await self._session.execute(stmt.order_by(TenantInvitation.created_at.desc()))
        return list(result.scalars().all())

    async def get_open_invitation_by_email_for_update(
        self, tenant_id: str, email: str
    ) -> TenantInvitation | None:
        result = await self._session.execute(
            select(TenantInvitation)
            .where(
                TenantInvitation.tenant_id == tenant_id,
                func.lower(TenantInvitation.email) == email.strip().lower(),
                TenantInvitation.accepted_at.is_(None),
            )
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_invitation_by_id_for_update(self, invitation_id: str) -> TenantInvitation | None:
        result = await self._session.execute(
            select(TenantInvitation).where(TenantInvitation.id == invitation_id).with_for_update()
        )
        return result.scalar_one_or_none()

    async def list_pending_invitations_for_user(
        self, user_id: str, now: datetime
    ) -> list[tuple[TenantInvitation, Tenant]]:
        await self.set_tx_auth_context(user_id=user_id)
        result = await self._session.execute(
            select(TenantInvitation, Tenant)
            .join(Tenant, Tenant.id == TenantInvitation.tenant_id)
            .where(
                TenantInvitation.user_id == user_id,
                TenantInvitation.accepted_at.is_(None),
                TenantInvitation.expires_at > now,
                Tenant.status == "active",
            )
            .order_by(TenantInvitation.created_at.asc())
        )
        return [(row[0], row[1]) for row in result.all()]

    async def delete_invitation_and_invited_membership(
        self, invitation: TenantInvitation, now: datetime
    ) -> None:
        del now
        await self.set_tx_auth_context(tenant_id=invitation.tenant_id)
        if invitation.user_id is not None:
            result = await self._session.execute(
                select(TenantMembership).where(
                    TenantMembership.user_id == invitation.user_id,
                    TenantMembership.tenant_id == invitation.tenant_id,
                    TenantMembership.status == "invited",
                )
            )
            membership = result.scalar_one_or_none()
            if membership is not None:
                await self._session.delete(membership)
        await self._session.delete(invitation)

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
    ) -> int:
        result = await self._session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoke_reason=reason)
        )
        return int(result.rowcount or 0)  # type: ignore[attr-defined]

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
        must_change_password: bool = False,
    ) -> int:
        res = await self._session.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                password_hash=password_hash,
                password_changed_at=now,
                must_change_password=must_change_password,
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
