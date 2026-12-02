"""Tenant-scoped member and invitation lifecycle operations (AUTH-04)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from icpe.db.auth_models import TenantInvitation, TenantMembership, User
from icpe.db.base import utcnow
from icpe.repositories.auth import AuthRepository
from icpe.schemas.tenants import (
    ExistingInvitationAcceptResponse,
    TenantInvitationCreateRequest,
    TenantInvitationCreateResponse,
    TenantInvitationRead,
    TenantMemberProvisionRequest,
    TenantMemberRead,
    TenantMemberUpdateRequest,
)
from icpe.security.auth import TenantContext
from icpe.security.passwords import BoundedArgon2idHasher
from icpe.security.rate_limit import AuthRateLimiter
from icpe.security.tokens import extract_ip_prefix, generate_opaque_token, hash_email, sha256_hex


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class TenantGovernanceService:
    def __init__(
        self, *, repo: AuthRepository, hasher: BoundedArgon2idHasher, rate_limiter: AuthRateLimiter
    ) -> None:
        self._repo = repo
        self._hasher = hasher
        self._rate_limiter = rate_limiter

    async def _bind(self, ctx: TenantContext) -> None:
        await self._repo.set_tx_auth_context(user_id=ctx.user_id, tenant_id=ctx.tenant_id)

    @staticmethod
    def _member_read(membership: TenantMembership, user: User) -> TenantMemberRead:
        return TenantMemberRead(
            user_id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=membership.role,
            status=membership.status,
            user_status=user.status,
            is_default=membership.is_default,
            invited_by=membership.invited_by,
            last_login_at=user.last_login_at,
            created_at=membership.created_at,
        )

    @staticmethod
    def _invitation_read(invitation: TenantInvitation) -> TenantInvitationRead:
        return TenantInvitationRead(
            id=invitation.id,
            tenant_id=invitation.tenant_id,
            email=invitation.email,
            role=invitation.role,
            kind="existing_user" if invitation.user_id is not None else "new_user",
            invited_by=invitation.invited_by,
            expires_at=invitation.expires_at,
            accepted_at=invitation.accepted_at,
            created_at=invitation.created_at,
        )

    @staticmethod
    def _admin_role_guard(ctx: TenantContext, role: str | None) -> None:
        if ctx.role == "admin" and role == "owner":
            raise HTTPException(status_code=403, detail="Only an owner can assign the owner role")

    async def list_members(
        self, ctx: TenantContext, *, status_filter: str | None = None
    ) -> list[TenantMemberRead]:
        await self._bind(ctx)
        rows = await self._repo.list_tenant_members(ctx.tenant_id, status_filter=status_filter)
        return [self._member_read(membership, user) for membership, user in rows]

    async def provision_member(
        self, ctx: TenantContext, payload: TenantMemberProvisionRequest, *, client_host: str | None
    ) -> TenantMemberRead:
        self._admin_role_guard(ctx, payload.role)
        await self._bind(ctx)
        if await self._repo.get_user_by_email(payload.email) is not None:
            raise HTTPException(
                status_code=409,
                detail="An account with this email already exists; use the invitation workflow.",
            )
        # Do expensive Argon2id work before taking row locks or writing rows.
        password_hash = await self._hasher.hash_password(
            payload.initial_password.get_secret_value()
        )
        try:
            user, membership = await self._repo.create_provisioned_user_and_membership(
                email=payload.email,
                display_name=payload.display_name,
                password_hash=password_hash,
                tenant_id=ctx.tenant_id,
                role=payload.role,
                invited_by=ctx.user_id,
            )
            await self._repo.add_security_event(
                event_type="tenant.member.provisioned",
                tenant_id=ctx.tenant_id,
                user_id=user.id,
                email_hash=hash_email(user.email),
                ip_prefix=extract_ip_prefix(client_host),
                details={"role": membership.role},
            )
            await self._repo.commit()
        except IntegrityError as exc:
            await self._repo.rollback()
            raise HTTPException(
                status_code=409,
                detail="An account with this email already exists; use the invitation workflow.",
            ) from exc
        return self._member_read(membership, user)

    async def update_member(
        self,
        ctx: TenantContext,
        user_id: str,
        payload: TenantMemberUpdateRequest,
        *,
        client_host: str | None,
    ) -> TenantMemberRead:
        self._admin_role_guard(ctx, payload.role)
        await self._bind(ctx)
        await self._repo.lock_tenant_for_update(ctx.tenant_id)
        row = await self._repo.get_tenant_membership_by_user_for_update(ctx.tenant_id, user_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Tenant member not found")
        membership, user = row
        if ctx.role == "admin" and membership.role == "owner":
            raise HTTPException(status_code=403, detail="Admins cannot manage tenant owners")
        if membership.status == "invited":
            raise HTTPException(
                status_code=409, detail="Invited memberships cannot be changed here"
            )

        old_role, old_status = membership.role, membership.status
        target_role = payload.role if payload.role is not None else old_role
        target_status = payload.status if payload.status is not None else old_status
        is_demoting_owner = (
            old_role == "owner" and target_role != "owner" and old_status == "active"
        )
        is_suspending_owner = (
            old_role == "owner" and target_status == "suspended" and old_status == "active"
        )
        if is_demoting_owner or is_suspending_owner:
            owners = await self._repo.lock_active_tenant_owners(ctx.tenant_id)
            if len(owners) <= 1:
                raise HTTPException(status_code=409, detail="A tenant must retain an active owner")

        role_changed = target_role != old_role
        status_changed = target_status != old_status
        membership.role = target_role
        membership.status = target_status
        revoke_sessions = role_changed or (status_changed and target_status == "suspended")
        if revoke_sessions:
            now = utcnow()
            await self._repo.revoke_tenant_user_refresh_tokens(
                user_id=user.id, tenant_id=ctx.tenant_id, reason="membership_revoked", now=now
            )
            await self._repo.bump_token_version(user_id=user.id)
        if role_changed or status_changed:
            event_type = (
                "tenant.member.suspended"
                if target_status == "suspended" and status_changed
                else "tenant.member.reactivated"
                if target_status == "active" and status_changed
                else "tenant.member.updated"
            )
            await self._repo.add_security_event(
                event_type=event_type,
                tenant_id=ctx.tenant_id,
                user_id=user.id,
                ip_prefix=extract_ip_prefix(client_host),
                details={"role": target_role, "status": target_status},
            )
            await self._repo.commit()
            if role_changed or status_changed:
                await self._rate_limiter.invalidate_authz_cache(user_id=user.id)
        return self._member_read(membership, user)

    async def delete_member(
        self, ctx: TenantContext, user_id: str, *, client_host: str | None
    ) -> None:
        await self._bind(ctx)
        await self._repo.lock_tenant_for_update(ctx.tenant_id)
        row = await self._repo.get_tenant_membership_by_user_for_update(ctx.tenant_id, user_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Tenant member not found")
        membership, user = row
        if ctx.role == "admin" and membership.role == "owner":
            raise HTTPException(status_code=403, detail="Admins cannot remove tenant owners")
        if membership.status == "invited":
            raise HTTPException(
                status_code=409,
                detail="Invited memberships must be removed by revoking the invitation",
            )
        if membership.role == "owner" and membership.status == "active":
            owners = await self._repo.lock_active_tenant_owners(ctx.tenant_id)
            if len(owners) <= 1:
                raise HTTPException(status_code=409, detail="A tenant must retain an active owner")
        await self._repo.revoke_tenant_user_refresh_tokens(
            user_id=user.id,
            tenant_id=ctx.tenant_id,
            reason="membership_revoked",
            now=utcnow(),
        )
        await self._repo.delete_membership_and_promote_default(membership)
        await self._repo.bump_token_version(user_id=user.id)
        await self._repo.add_security_event(
            event_type="tenant.member.removed",
            tenant_id=ctx.tenant_id,
            user_id=user.id,
            ip_prefix=extract_ip_prefix(client_host),
        )
        await self._repo.commit()
        await self._rate_limiter.invalidate_authz_cache(user_id=user.id)

    async def list_invitations(self, ctx: TenantContext) -> list[TenantInvitationRead]:
        await self._bind(ctx)
        return [
            self._invitation_read(row)
            for row in await self._repo.list_tenant_invitations(
                ctx.tenant_id, include_expired=True, now=utcnow()
            )
        ]

    async def create_invitation(
        self,
        ctx: TenantContext,
        payload: TenantInvitationCreateRequest,
        *,
        client_ip: str | None,
        client_host: str | None,
    ) -> TenantInvitationCreateResponse:
        await self._rate_limiter.check_invitation_create(
            tenant_id=ctx.tenant_id, actor_user_id=ctx.user_id, client_ip=client_ip
        )
        self._admin_role_guard(ctx, payload.role)
        await self._bind(ctx)
        user = await self._repo.get_user_by_email(payload.email)
        if user is not None and user.status != "active":
            raise HTTPException(status_code=409, detail="This account cannot be invited")
        if user is not None and await self._repo.get_tenant_membership_for_update(
            ctx.tenant_id, user.id
        ):
            raise HTTPException(status_code=409, detail="This user already has a tenant membership")
        if await self._repo.get_open_invitation_by_email_for_update(ctx.tenant_id, payload.email):
            raise HTTPException(status_code=409, detail="An open invitation already exists")
        raw_token = generate_opaque_token() if user is None else None
        now = utcnow()
        try:
            if user is not None:
                await self._repo.create_existing_user_invitation_membership(
                    tenant_id=ctx.tenant_id,
                    user_id=user.id,
                    role=payload.role,
                    invited_by=ctx.user_id,
                )
            invitation = await self._repo.create_tenant_invitation(
                tenant_id=ctx.tenant_id,
                user_id=user.id if user is not None else None,
                email=payload.email,
                role=payload.role,
                token_hash=sha256_hex(raw_token) if raw_token is not None else None,
                invited_by=ctx.user_id,
                expires_at=now + timedelta(hours=24),
            )
            await self._repo.add_security_event(
                event_type="tenant.invitation.created",
                tenant_id=ctx.tenant_id,
                user_id=user.id if user is not None else None,
                email_hash=hash_email(payload.email),
                ip_prefix=extract_ip_prefix(client_host),
                details={"invitation_id": invitation.id, "role": invitation.role},
            )
            await self._repo.commit()
        except IntegrityError as exc:
            await self._repo.rollback()
            raise HTTPException(
                status_code=409, detail="An open invitation already exists"
            ) from exc
        return TenantInvitationCreateResponse(
            invitation=self._invitation_read(invitation), one_time_invite_token=raw_token
        )

    async def _owned_invitation(self, ctx: TenantContext, invitation_id: str) -> TenantInvitation:
        await self._bind(ctx)
        invitation = await self._repo.get_invitation_by_id_for_update(invitation_id)
        if invitation is None or invitation.tenant_id != ctx.tenant_id:
            raise HTTPException(status_code=404, detail="Invitation not found")
        if ctx.role != "owner" and invitation.role == "owner":
            raise HTTPException(
                status_code=403, detail="Only an owner can manage owner invitations"
            )
        if invitation.accepted_at is not None:
            raise HTTPException(status_code=409, detail="Invitation has already been accepted")
        return invitation

    async def revoke_invitation(
        self, ctx: TenantContext, invitation_id: str, *, client_host: str | None
    ) -> None:
        invitation = await self._owned_invitation(ctx, invitation_id)
        await self._repo.delete_invitation_and_invited_membership(invitation, utcnow())
        await self._repo.add_security_event(
            event_type="tenant.invitation.revoked",
            tenant_id=ctx.tenant_id,
            user_id=invitation.user_id,
            email_hash=hash_email(invitation.email),
            ip_prefix=extract_ip_prefix(client_host),
            details={"invitation_id": invitation.id, "role": invitation.role},
        )
        await self._repo.commit()

    async def resend_invitation(
        self,
        ctx: TenantContext,
        invitation_id: str,
        *,
        client_ip: str | None,
        client_host: str | None,
    ) -> TenantInvitationCreateResponse:
        await self._rate_limiter.check_invitation_resend(
            tenant_id=ctx.tenant_id,
            actor_user_id=ctx.user_id,
            invitation_id=invitation_id,
            client_ip=client_ip,
        )
        invitation = await self._owned_invitation(ctx, invitation_id)
        raw_token = generate_opaque_token() if invitation.user_id is None else None
        now = utcnow()
        invitation.token_hash = sha256_hex(raw_token) if raw_token is not None else None
        invitation.expires_at = now + timedelta(hours=24)
        invitation.invited_by = ctx.user_id
        await self._repo.add_security_event(
            event_type="tenant.invitation.resent",
            tenant_id=ctx.tenant_id,
            user_id=invitation.user_id,
            email_hash=hash_email(invitation.email),
            ip_prefix=extract_ip_prefix(client_host),
            details={"invitation_id": invitation.id, "role": invitation.role},
        )
        await self._repo.commit()
        return TenantInvitationCreateResponse(
            invitation=self._invitation_read(invitation), one_time_invite_token=raw_token
        )

    async def accept_invitation(
        self, user_id: str, invitation_id: str, *, client_host: str | None
    ) -> ExistingInvitationAcceptResponse:
        invitation = await self._repo.get_invitation_by_id_for_update(invitation_id)
        if invitation is None:
            raise HTTPException(status_code=404, detail="Invitation not found")
        if invitation.user_id is None or invitation.user_id != user_id:
            raise HTTPException(status_code=403, detail="Invitation is not assigned to this user")
        if invitation.accepted_at is not None:
            raise HTTPException(status_code=409, detail="Invitation has already been accepted")
        now = utcnow()
        if _as_utc(invitation.expires_at) <= now:
            raise HTTPException(status_code=404, detail="Invitation has expired")
        await self._repo.set_tx_auth_context(user_id=user_id, tenant_id=invitation.tenant_id)
        tenant = await self._repo.get_tenant_by_id(invitation.tenant_id)
        if tenant is None or tenant.status != "active":
            raise HTTPException(status_code=404, detail="Invitation tenant is unavailable")
        membership = await self._repo.get_tenant_membership_for_update(
            invitation.tenant_id, user_id
        )
        if membership is None or membership.status != "invited":
            raise HTTPException(status_code=409, detail="Invited membership is unavailable")
        is_default = not await self._repo.has_default_membership(user_id)
        await self._repo.promote_invited_membership(membership, is_default=is_default)
        invitation.accepted_at = now
        await self._repo.add_security_event(
            event_type="tenant.invitation.accepted",
            tenant_id=invitation.tenant_id,
            user_id=user_id,
            ip_prefix=extract_ip_prefix(client_host),
            details={"invitation_id": invitation.id, "role": membership.role},
        )
        await self._repo.commit()
        await self._rate_limiter.invalidate_authz_cache(user_id=user_id)
        return ExistingInvitationAcceptResponse(
            tenant_id=tenant.id,
            tenant_name=tenant.name,
            role=membership.role,
            status="active",
        )
