"""ORM constraint, uniqueness, cascade, and composite FK tests for ADR-005 auth models."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.auth_models import (
    AuthSecurityEvent,
    ExternalIdentity,
    RefreshToken,
    TenantInvitation,
    TenantMembership,
    User,
)
from icpe.db.models import Tenant


@pytest.mark.asyncio
async def test_user_email_case_insensitive_unique_and_constraints(
    db_session: AsyncSession,
) -> None:
    user = User(
        email="Admin@Example.COM",
        display_name="Primary Admin",
        password_hash="argon2id$dummyhash",
    )
    sso_only = User(
        email="sso-user@example.com",
        display_name="SSO User",
        password_hash=None,
    )
    db_session.add_all([user, sso_only])
    await db_session.commit()

    # Case-insensitive email uniqueness enforced by uq_users_email_lower
    async with db_session.begin_nested():
        db_session.add(
            User(
                email="admin@example.com",
                display_name="Duplicate Email",
                password_hash="argon2id$other",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Check constraints on status, token_version, and failed_login_attempts
    for bad_user in (
        User(email="bad1@example.com", display_name="Bad Status", status="deleted"),
        User(email="bad2@example.com", display_name="Bad TV", token_version=0),
        User(email="bad3@example.com", display_name="Bad Fails", failed_login_attempts=-1),
    ):
        async with db_session.begin_nested():
            db_session.add(bad_user)
            with pytest.raises(IntegrityError):
                await db_session.flush()


@pytest.mark.asyncio
async def test_tenant_membership_uniqueness_checks_and_invited_by_set_null(
    db_session: AsyncSession,
) -> None:
    tenant = Tenant(id="t-mem-1", name="Tenant Mem 1", status="active")
    member_user = User(email="member@example.com", display_name="Member")
    inviter_user = User(email="inviter@example.com", display_name="Inviter")
    db_session.add_all([tenant, member_user, inviter_user])
    await db_session.flush()

    membership = TenantMembership(
        user_id=member_user.id,
        tenant_id=tenant.id,
        role="editor",
        status="active",
        invited_by=inviter_user.id,
    )
    db_session.add(membership)
    await db_session.commit()

    # Duplicate (user_id, tenant_id) rejected
    async with db_session.begin_nested():
        db_session.add(
            TenantMembership(
                user_id=member_user.id,
                tenant_id=tenant.id,
                role="viewer",
                status="active",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Invalid role or status rejected
    for bad_kwargs in (
        {"role": "superadmin", "status": "active"},
        {"role": "admin", "status": "pending"},
    ):
        other_user = User(email=f"other-{bad_kwargs['role']}@example.com", display_name="Other")
        db_session.add(other_user)
        await db_session.flush()
        async with db_session.begin_nested():
            db_session.add(
                TenantMembership(
                    user_id=other_user.id,
                    tenant_id=tenant.id,
                    role=bad_kwargs["role"],
                    status=bad_kwargs["status"],
                )
            )
            with pytest.raises(IntegrityError):
                await db_session.flush()

    # Deleting inviter sets invited_by=NULL without deleting membership
    await db_session.delete(inviter_user)
    await db_session.commit()
    await db_session.refresh(membership)
    assert membership.invited_by is None


@pytest.mark.asyncio
async def test_refresh_token_composite_fk_rotation_and_cascades(
    db_session: AsyncSession,
) -> None:
    now = datetime.now(UTC)
    t1 = Tenant(id="t-rt-1", name="Tenant RT 1", status="active")
    t2 = Tenant(id="t-rt-2", name="Tenant RT 2", status="active")
    u1 = User(email="rt-user@example.com", display_name="RT User")
    db_session.add_all([t1, t2, u1])
    await db_session.flush()

    m1 = TenantMembership(user_id=u1.id, tenant_id=t1.id, role="admin", status="active")
    db_session.add(m1)
    await db_session.commit()

    # Cannot issue refresh token for tenant without a TenantMembership row
    async with db_session.begin_nested():
        db_session.add(
            RefreshToken(
                user_id=u1.id,
                tenant_id=t2.id,
                family_id="fam-bad",
                token_hash="1" * 64,
                family_created_at=now,
                expires_at=now + timedelta(days=7),
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Valid refresh token + rotation chain
    rt1 = RefreshToken(
        user_id=u1.id,
        tenant_id=t1.id,
        family_id="fam-1",
        token_hash="a" * 64,
        family_created_at=now,
        expires_at=now + timedelta(days=7),
        ip_prefix="192.0.2.0/24",
        user_agent_hash="b" * 64,
    )
    db_session.add(rt1)
    await db_session.commit()

    # Cannot reassign existing refresh token to a tenant without membership
    async with db_session.begin_nested():
        rt1.tenant_id = t2.id
        with pytest.raises(IntegrityError):
            await db_session.flush()
    await db_session.refresh(rt1)

    rt2 = RefreshToken(
        user_id=u1.id,
        tenant_id=t1.id,
        family_id="fam-1",
        token_hash="c" * 64,
        parent_token_id=rt1.id,
        family_created_at=now,
        expires_at=now + timedelta(days=7),
    )
    db_session.add(rt2)
    await db_session.flush()
    rt1.replaced_by_token_id = rt2.id
    rt1.revoked_at = now
    rt1.revoke_reason = "rotated"
    await db_session.commit()

    # Invalid revoke_reason rejected
    async with db_session.begin_nested():
        rt2.revoke_reason = "arbitrary"
        with pytest.raises(IntegrityError):
            await db_session.flush()
    await db_session.refresh(rt2)

    # Suspending membership preserves revoked tokens for replay detection
    m1.status = "suspended"
    rt2.revoked_at = now
    rt2.revoke_reason = "membership_revoked"
    await db_session.commit()

    # Deleting user cascades cleanly through both TenantMembership and RefreshToken
    await db_session.delete(u1)
    await db_session.commit()
    remaining_tokens = (await db_session.execute(select(RefreshToken))).scalars().all()
    assert remaining_tokens == []


@pytest.mark.asyncio
async def test_tenant_invitation_dual_mode_and_open_email_partial_index(
    db_session: AsyncSession,
) -> None:
    now = datetime.now(UTC)
    tenant = Tenant(id="t-inv-1", name="Tenant Inv 1", status="active")
    u1 = User(email="existing1@example.com", display_name="Existing 1")
    u2 = User(email="existing2@example.com", display_name="Existing 2")
    db_session.add_all([tenant, u1, u2])
    await db_session.flush()

    # Multiple existing-user invitations with token_hash=None must succeed
    inv1 = TenantInvitation(
        tenant_id=tenant.id,
        user_id=u1.id,
        email="existing1@example.com",
        role="editor",
        token_hash=None,
        expires_at=now + timedelta(hours=24),
    )
    inv2 = TenantInvitation(
        tenant_id=tenant.id,
        user_id=u2.id,
        email="existing2@example.com",
        role="viewer",
        token_hash=None,
        expires_at=now + timedelta(hours=24),
    )
    # New-user invitation with user_id=None and token_hash set
    inv_new = TenantInvitation(
        tenant_id=tenant.id,
        user_id=None,
        email="NewUser@Example.COM",
        role="admin",
        token_hash="d" * 64,
        expires_at=now + timedelta(hours=24),
    )
    db_session.add_all([inv1, inv2, inv_new])
    await db_session.commit()

    # Reject neither user_id nor token_hash
    async with db_session.begin_nested():
        db_session.add(
            TenantInvitation(
                tenant_id=tenant.id,
                user_id=None,
                email="orphan@example.com",
                role="viewer",
                token_hash=None,
                expires_at=now + timedelta(hours=24),
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Reject duplicate open invitation for same (tenant_id, lower(email))
    async with db_session.begin_nested():
        db_session.add(
            TenantInvitation(
                tenant_id=tenant.id,
                user_id=None,
                email="newuser@example.com",
                role="editor",
                token_hash="e" * 64,
                expires_at=now + timedelta(hours=24),
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # After redemption (user_id populated + accepted_at set), a fresh open invite is allowed
    redeemed_user = User(email="newuser@example.com", display_name="New User")
    db_session.add(redeemed_user)
    await db_session.flush()
    inv_new.user_id = redeemed_user.id
    inv_new.accepted_at = now
    await db_session.commit()

    reinvite = TenantInvitation(
        tenant_id=tenant.id,
        user_id=redeemed_user.id,
        email="newuser@example.com",
        role="editor",
        token_hash=None,
        expires_at=now + timedelta(hours=24),
    )
    db_session.add(reinvite)
    await db_session.commit()


@pytest.mark.asyncio
async def test_security_events_retention_and_external_identities(
    db_session: AsyncSession,
) -> None:
    tenant = Tenant(id="t-sec-1", name="Tenant Sec 1", status="active")
    user = User(email="ext@example.com", display_name="Ext User")
    db_session.add_all([tenant, user])
    await db_session.flush()

    ext = ExternalIdentity(
        user_id=user.id,
        provider="oidc_corp",
        external_subject="sub-12345",
    )
    pre_tenant_evt = AuthSecurityEvent(
        event_type="auth.login.failed",
        tenant_id=None,
        user_id=None,
        email_hash="f" * 64,
        ip_prefix="198.51.100.0/24",
        details_json={"reason": "invalid_credentials"},
    )
    tenant_evt = AuthSecurityEvent(
        event_type="auth.password.operator_reset",
        tenant_id=tenant.id,
        user_id=user.id,
        email_hash="f" * 64,
        details_json={"ticket": "SEC-101"},
    )
    db_session.add_all([ext, pre_tenant_evt, tenant_evt])
    await db_session.commit()

    # Duplicate (provider, external_subject) rejected
    other_user = User(email="ext2@example.com", display_name="Ext User 2")
    db_session.add(other_user)
    await db_session.flush()
    async with db_session.begin_nested():
        db_session.add(
            ExternalIdentity(
                user_id=other_user.id,
                provider="oidc_corp",
                external_subject="sub-12345",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Deleting tenant and user removes ExternalIdentity via cascade but retains AuthSecurityEvent
    await db_session.delete(user)
    await db_session.delete(tenant)
    await db_session.commit()

    events = (await db_session.execute(select(AuthSecurityEvent))).scalars().all()
    assert len(events) == 2
    assert (await db_session.execute(select(ExternalIdentity))).scalars().all() == []
