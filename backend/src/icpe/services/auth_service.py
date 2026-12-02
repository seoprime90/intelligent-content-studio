"""Internal authentication, session lifecycle, and onboarding service (AUTH-02)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError

from icpe.config import Settings
from icpe.db.auth_models import RefreshToken, TenantMembership, User
from icpe.db.base import utcnow
from icpe.db.models import Tenant
from icpe.repositories.auth import AuthRepository
from icpe.schemas.auth import (
    AuthMeResponse,
    AuthTenantSummary,
    AuthUserRead,
    InvitationAcceptRequest,
    InvitationAcceptResponse,
    LoginRequest,
    LoginResponse,
    PasswordChangeRequest,
    RefreshResponse,
    SwitchTenantResponse,
)
from icpe.schemas.tenants import PendingInvitationRead
from icpe.security.auth import PasswordChangeRequiredError
from icpe.security.passwords import BoundedArgon2idHasher, PasswordPolicyError
from icpe.security.rate_limit import AuthRateLimiter
from icpe.security.tokens import (
    Ed25519KeyRing,
    TokenValidationError,
    extract_ip_prefix,
    generate_opaque_token,
    hash_email,
    hash_user_agent,
    sha256_hex,
)

GENERIC_LOGIN_ERROR_DETAIL = "Invalid email or password"


class InvalidCredentialsError(Exception):
    """Raised on authentication failures (401), optionally clearing cookies."""

    def __init__(self, detail: str, *, clear_cookies: bool = False) -> None:
        super().__init__(detail)
        self.clear_cookies = clear_cookies


class NoTenantMembershipError(PermissionError):
    """Raised when an authenticated user lacks active membership in the requested tenant (403)."""


class RefreshRaceRetryError(Exception):
    """Raised on bounded single-retry concurrent refresh collision (409)."""


class InvitationNotFoundOrExpiredError(Exception):
    """Raised when an invitation token does not exist or has expired (404)."""


class InvitationConflictError(Exception):
    """Raised when an invitation has already been redeemed or conflicts with existing user (409)."""


@dataclass(frozen=True, slots=True)
class IssuedAuthResult[ResponseT]:
    """Service result paired with cookie values for the HTTP router."""

    payload: ResponseT
    refresh_token: str
    csrf_token: str
    cookie_max_age_seconds: int


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _to_user_read(user: User) -> AuthUserRead:
    return AuthUserRead(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        status=user.status,
        must_change_password=user.must_change_password,
        is_platform_admin=user.is_platform_admin,
        last_login_at=user.last_login_at,
    )


def _to_tenant_summary(membership: TenantMembership, tenant: Tenant) -> AuthTenantSummary:
    return AuthTenantSummary(
        id=tenant.id,
        name=tenant.name,
        role=membership.role,
        status=membership.status,
        is_default=membership.is_default,
    )


class AuthService:
    """Implements all 8 AUTH-02 authentication endpoints with strict security invariants."""

    def __init__(
        self,
        *,
        settings: Settings,
        repo: AuthRepository,
        hasher: BoundedArgon2idHasher,
        keyring: Ed25519KeyRing,
        rate_limiter: AuthRateLimiter,
    ) -> None:
        self._settings = settings
        self._repo = repo
        self._hasher = hasher
        self._keyring = keyring
        self._rate_limiter = rate_limiter

    async def login(
        self,
        *,
        payload: LoginRequest,
        client_host: str | None,
        user_agent: str | None,
    ) -> IssuedAuthResult[LoginResponse]:
        email_hash = hash_email(payload.email)
        ip_prefix = extract_ip_prefix(client_host)
        ua_hash = hash_user_agent(user_agent)

        # 1. Pre-hash Redis rate-limit gate (degrades safely on Redis outage).
        await self._rate_limiter.check_login(client_ip=client_host, email_hash=email_hash)

        # 2. Query `users` alone (no `tenants` join prior to setting TX GUCs).
        user = await self._repo.get_user_by_email(payload.email)

        # 3. Execute exactly one bounded Argon2id verify regardless of existence/lock/status.
        if user is not None and user.password_hash is not None:
            password_valid = await self._hasher.verify_password(
                payload.password, user.password_hash
            )
        else:
            password_valid = await self._hasher.verify_dummy(payload.password)

        now = utcnow()

        # 4. Uniform 401 non-enumeration handling across unknown/disabled/locked/invalid states.
        if user is None:
            await self._repo.add_security_event(
                event_type="auth.login.failed",
                email_hash=email_hash,
                ip_prefix=ip_prefix,
                details={"reason": "unknown_account"},
            )
            await self._repo.commit()
            raise InvalidCredentialsError(GENERIC_LOGIN_ERROR_DETAIL)

        if user.status != "active":
            await self._repo.add_security_event(
                event_type="auth.login.disabled",
                user_id=user.id,
                email_hash=email_hash,
                ip_prefix=ip_prefix,
            )
            await self._repo.commit()
            raise InvalidCredentialsError(GENERIC_LOGIN_ERROR_DETAIL)

        if user.locked_until is not None and _as_utc(user.locked_until) > now:
            await self._repo.add_security_event(
                event_type="auth.login.locked",
                user_id=user.id,
                email_hash=email_hash,
                ip_prefix=ip_prefix,
            )
            await self._repo.commit()
            raise InvalidCredentialsError(GENERIC_LOGIN_ERROR_DETAIL)

        if not password_valid or user.password_hash is None:
            attempts, locked_until = await self._repo.record_failed_login_atomic(
                user_id=user.id, now=now
            )
            await self._repo.add_security_event(
                event_type="auth.login.failed",
                user_id=user.id,
                email_hash=email_hash,
                ip_prefix=ip_prefix,
                details={"failed_attempts": attempts},
            )
            if attempts in (5, 10) and locked_until is not None:
                await self._repo.add_security_event(
                    event_type="auth.account.locked",
                    user_id=user.id,
                    email_hash=email_hash,
                    ip_prefix=ip_prefix,
                    details={
                        "failed_attempts": attempts,
                        "locked_until": _as_utc(locked_until).isoformat(),
                    },
                )
            await self._repo.commit()
            raise InvalidCredentialsError(GENERIC_LOGIN_ERROR_DETAIL)

        # 5. Bind transaction-local user GUC before querying `tenants` / `tenant_memberships`.
        await self._repo.set_tx_auth_context(user_id=user.id)
        membership_rows = await self._repo.list_active_memberships_with_tenants(user.id)
        if not membership_rows:
            await self._repo.add_security_event(
                event_type="auth.login.no_membership",
                user_id=user.id,
                email_hash=email_hash,
                ip_prefix=ip_prefix,
            )
            await self._repo.commit()
            raise NoTenantMembershipError("No active tenant membership")

        selected: tuple[TenantMembership, Tenant] | None = None
        if payload.tenant_id is not None:
            for m, t in membership_rows:
                if t.id == payload.tenant_id:
                    selected = (m, t)
                    break
            if selected is None:
                await self._repo.add_security_event(
                    event_type="auth.login.no_membership",
                    user_id=user.id,
                    tenant_id=payload.tenant_id,
                    email_hash=email_hash,
                    ip_prefix=ip_prefix,
                )
                await self._repo.commit()
                raise NoTenantMembershipError("No active tenant membership")
        else:
            selected = membership_rows[0]

        active_membership, active_tenant = selected
        await self._repo.set_tx_auth_context(tenant_id=active_tenant.id)
        await self._repo.reset_login_failures(user_id=user.id, now=now)

        raw_refresh = generate_opaque_token(32)
        csrf_token = generate_opaque_token(32)
        refresh_ttl = self._settings.icpe_jwt_refresh_ttl_seconds
        await self._repo.create_refresh_token(
            user_id=user.id,
            tenant_id=active_tenant.id,
            token_hash=sha256_hex(raw_refresh),
            expires_at=now + timedelta(seconds=refresh_ttl),
            now=now,
            ip_prefix=ip_prefix,
            user_agent_hash=ua_hash,
        )
        access_token, expires_in = self._keyring.issue_access_token(
            user_id=user.id,
            tenant_id=active_tenant.id,
            role=active_membership.role,
            token_version=user.token_version,
            now=now,
        )
        await self._repo.add_security_event(
            event_type="auth.login.succeeded",
            tenant_id=active_tenant.id,
            user_id=user.id,
            email_hash=email_hash,
            ip_prefix=ip_prefix,
        )
        await self._repo.commit()

        user.failed_login_attempts = 0
        user.locked_until = None
        user.last_login_at = now
        summaries = [_to_tenant_summary(m, t) for m, t in membership_rows]
        active_summary = _to_tenant_summary(active_membership, active_tenant)
        return IssuedAuthResult(
            payload=LoginResponse(
                access_token=access_token,
                expires_in=expires_in,
                csrf_token=csrf_token,
                user=_to_user_read(user),
                active_tenant=active_summary,
                memberships=summaries,
            ),
            refresh_token=raw_refresh,
            csrf_token=csrf_token,
            cookie_max_age_seconds=refresh_ttl,
        )

    async def refresh(
        self,
        *,
        raw_refresh_token: str | None,
        client_host: str | None,
        user_agent: str | None,
    ) -> IssuedAuthResult[RefreshResponse]:
        if not raw_refresh_token or not raw_refresh_token.strip():
            raise InvalidCredentialsError("Missing refresh session cookie.", clear_cookies=True)

        token_hash = sha256_hex(raw_refresh_token.strip())
        await self._rate_limiter.check_refresh(client_ip=client_host, token_hash_prefix=token_hash)

        ip_prefix = extract_ip_prefix(client_host)
        ua_hash = hash_user_agent(user_agent)

        # Acquire READ COMMITTED + SELECT ... FOR UPDATE on the presented token row.
        rt = await self._repo.get_refresh_token_by_hash_for_update(token_hash)
        if rt is None:
            raise InvalidCredentialsError("Invalid or expired refresh token.", clear_cookies=True)
        now = utcnow()

        if rt.revoked_at is not None:
            if await self._is_valid_refresh_grace(
                rt=rt, now=now, ip_prefix=ip_prefix, ua_hash=ua_hash
            ):
                await self._repo.mark_refresh_grace_used(token=rt, now=now)
                await self._repo.add_security_event(
                    event_type="auth.refresh.race_retry",
                    tenant_id=rt.tenant_id,
                    user_id=rt.user_id,
                    ip_prefix=ip_prefix,
                    details={"family_id": rt.family_id},
                )
                await self._repo.commit()
                raise RefreshRaceRetryError(
                    "Concurrent refresh retry detected; retry once with rotated token."
                )

            await self._repo.revoke_refresh_family(
                family_id=rt.family_id,
                reason="reuse_detected",
                now=now,
                bump_user_token_version_for=rt.user_id,
            )
            await self._repo.add_security_event(
                event_type="auth.refresh_reuse_detected",
                tenant_id=rt.tenant_id,
                user_id=rt.user_id,
                ip_prefix=ip_prefix,
                details={
                    "family_id": rt.family_id,
                    "prior_reason": rt.revoke_reason,
                },
            )
            await self._repo.commit()
            raise InvalidCredentialsError("Refresh token reuse detected.", clear_cookies=True)

        # Active token expiry & 30-day absolute family cap.
        abs_deadline = _as_utc(rt.family_created_at) + timedelta(
            seconds=self._settings.icpe_jwt_refresh_absolute_ttl_seconds
        )
        if _as_utc(rt.expires_at) <= now or abs_deadline <= now:
            await self._repo.revoke_refresh_family(family_id=rt.family_id, reason="logout", now=now)
            await self._repo.add_security_event(
                event_type="auth.refresh.expired",
                tenant_id=rt.tenant_id,
                user_id=rt.user_id,
                ip_prefix=ip_prefix,
                details={"family_id": rt.family_id},
            )
            await self._repo.commit()
            raise InvalidCredentialsError("Refresh session has expired.", clear_cookies=True)

        await self._repo.set_tx_auth_context(user_id=rt.user_id, tenant_id=rt.tenant_id)
        user = await self._repo.get_user_by_id(rt.user_id)
        membership_row = await self._repo.get_active_membership_with_tenant(
            user_id=rt.user_id, tenant_id=rt.tenant_id
        )
        if (
            user is None
            or user.status != "active"
            or (user.locked_until is not None and _as_utc(user.locked_until) > now)
            or membership_row is None
        ):
            await self._repo.revoke_refresh_family(
                family_id=rt.family_id, reason="membership_revoked", now=now
            )
            await self._repo.commit()
            raise InvalidCredentialsError("Session is no longer active.", clear_cookies=True)

        membership, _tenant = membership_row
        sliding_ttl = self._settings.icpe_jwt_refresh_ttl_seconds
        new_expires_at = min(now + timedelta(seconds=sliding_ttl), abs_deadline)
        cookie_max_age = max(1, min(sliding_ttl, int((new_expires_at - now).total_seconds())))

        raw_new_refresh = generate_opaque_token(32)
        new_csrf = generate_opaque_token(32)
        await self._repo.rotate_refresh_token(
            current_token=rt,
            new_token_hash=sha256_hex(raw_new_refresh),
            new_expires_at=new_expires_at,
            now=now,
            ip_prefix=ip_prefix,
            user_agent_hash=ua_hash,
        )
        access_token, expires_in = self._keyring.issue_access_token(
            user_id=user.id,
            tenant_id=rt.tenant_id,
            role=membership.role,
            token_version=user.token_version,
            now=now,
        )
        await self._repo.add_security_event(
            event_type="auth.refresh.rotated",
            tenant_id=rt.tenant_id,
            user_id=user.id,
            ip_prefix=ip_prefix,
            details={"family_id": rt.family_id},
        )
        await self._repo.commit()

        return IssuedAuthResult(
            payload=RefreshResponse(
                access_token=access_token,
                expires_in=expires_in,
                csrf_token=new_csrf,
            ),
            refresh_token=raw_new_refresh,
            csrf_token=new_csrf,
            cookie_max_age_seconds=cookie_max_age,
        )

    async def _is_valid_refresh_grace(
        self,
        *,
        rt: RefreshToken,
        now: datetime,
        ip_prefix: str | None,
        ua_hash: str | None,
    ) -> bool:
        if rt.revoke_reason != "rotated" or rt.revoked_at is None:
            return False
        if rt.grace_used_at is not None or not rt.replaced_by_token_id:
            return False
        grace_window = timedelta(seconds=self._settings.icpe_jwt_refresh_grace_seconds)
        if (now - _as_utc(rt.revoked_at)) > grace_window:
            return False
        if rt.ip_prefix != ip_prefix or rt.user_agent_hash != ua_hash:
            return False

        child = await self._repo.get_refresh_token_by_id(rt.replaced_by_token_id)
        if child is None or child.revoked_at is not None or _as_utc(child.expires_at) <= now:
            return False

        await self._repo.set_tx_auth_context(user_id=rt.user_id, tenant_id=rt.tenant_id)
        user = await self._repo.get_user_by_id(rt.user_id)
        if (
            user is None
            or user.status != "active"
            or (user.locked_until is not None and _as_utc(user.locked_until) > now)
        ):
            return False
        membership_row = await self._repo.get_active_membership_with_tenant(
            user_id=rt.user_id, tenant_id=rt.tenant_id
        )
        return membership_row is not None

    async def logout(self, *, raw_refresh_token: str | None, client_host: str | None) -> None:
        if not raw_refresh_token or not raw_refresh_token.strip():
            return
        now = utcnow()
        ip_prefix = extract_ip_prefix(client_host)
        rt = await self._repo.get_refresh_token_by_hash_for_update(
            sha256_hex(raw_refresh_token.strip())
        )
        if rt is not None and rt.revoked_at is None:
            await self._repo.revoke_refresh_family(family_id=rt.family_id, reason="logout", now=now)
            await self._repo.add_security_event(
                event_type="auth.logout.succeeded",
                tenant_id=rt.tenant_id,
                user_id=rt.user_id,
                ip_prefix=ip_prefix,
                details={"family_id": rt.family_id},
            )
            await self._repo.commit()

    async def logout_all(self, *, bearer_token: str | None, client_host: str | None) -> None:
        user, _membership, _tenant = await self._authenticate_bearer(bearer_token)
        now = utcnow()
        ip_prefix = extract_ip_prefix(client_host)
        await self._repo.revoke_all_user_refresh_tokens(
            user_id=user.id, reason="logout_all", now=now
        )
        await self._repo.bump_token_version(user_id=user.id)
        await self._repo.add_security_event(
            event_type="auth.logout_all.succeeded",
            user_id=user.id,
            ip_prefix=ip_prefix,
        )
        await self._repo.commit()
        await self._rate_limiter.invalidate_authz_cache(user_id=user.id)

    async def get_me(self, *, bearer_token: str | None) -> AuthMeResponse:
        user, active_membership, active_tenant = await self._authenticate_bearer(bearer_token)
        membership_rows = await self._repo.list_active_memberships_with_tenants(user.id)
        return AuthMeResponse(
            user=_to_user_read(user),
            active_tenant=_to_tenant_summary(active_membership, active_tenant),
            memberships=[_to_tenant_summary(m, t) for m, t in membership_rows],
        )

    async def authenticate_identity(self, bearer_token: str | None) -> User:
        """Validate the bearer identity without requiring its active tenant membership."""
        if not bearer_token or not bearer_token.lower().startswith("bearer "):
            raise InvalidCredentialsError("Authentication required")
        try:
            claims = self._keyring.verify_access_token(bearer_token[7:].strip())
        except TokenValidationError as exc:
            raise InvalidCredentialsError("Invalid or expired bearer token") from exc
        await self._repo.set_tx_auth_context(user_id=claims.user_id)
        user = await self._repo.get_user_by_id(claims.user_id)
        now = utcnow()
        if (
            user is None
            or user.status != "active"
            or user.token_version != claims.token_version
            or (user.locked_until is not None and _as_utc(user.locked_until) > now)
        ):
            raise InvalidCredentialsError("Invalid or expired bearer token")
        if user.must_change_password:
            raise PasswordChangeRequiredError()
        return user

    async def list_pending_invitations(
        self, bearer_token: str | None
    ) -> list[PendingInvitationRead]:
        user = await self.authenticate_identity(bearer_token)
        rows = await self._repo.list_pending_invitations_for_user(user.id, utcnow())
        return [
            PendingInvitationRead(
                id=invitation.id,
                tenant_id=tenant.id,
                tenant_name=tenant.name,
                role=invitation.role,
                invited_by=invitation.invited_by,
                expires_at=invitation.expires_at,
                created_at=invitation.created_at,
            )
            for invitation, tenant in rows
        ]

    async def switch_tenant(
        self,
        *,
        bearer_token: str | None,
        target_tenant_id: str,
        raw_refresh_token: str | None,
        client_host: str | None,
        user_agent: str | None,
    ) -> IssuedAuthResult[SwitchTenantResponse]:
        user, _cur_m, _cur_t = await self._authenticate_bearer(bearer_token)
        if user.must_change_password:
            raise PasswordChangeRequiredError()
        await self._rate_limiter.check_switch_tenant(user_id=user.id)

        if not raw_refresh_token or not raw_refresh_token.strip():
            raise InvalidCredentialsError("Missing refresh session cookie.", clear_cookies=True)

        ip_prefix = extract_ip_prefix(client_host)
        ua_hash = hash_user_agent(user_agent)
        now = utcnow()
        rt = await self._repo.get_refresh_token_by_hash_for_update(
            sha256_hex(raw_refresh_token.strip())
        )
        if (
            rt is None
            or rt.user_id != user.id
            or rt.revoked_at is not None
            or _as_utc(rt.expires_at) <= now
        ):
            raise InvalidCredentialsError("Invalid or expired refresh token.", clear_cookies=True)

        abs_deadline = _as_utc(rt.family_created_at) + timedelta(
            seconds=self._settings.icpe_jwt_refresh_absolute_ttl_seconds
        )
        if abs_deadline <= now:
            await self._repo.revoke_refresh_family(family_id=rt.family_id, reason="logout", now=now)
            await self._repo.commit()
            raise InvalidCredentialsError("Refresh session has expired.", clear_cookies=True)

        await self._repo.set_tx_auth_context(user_id=user.id, tenant_id=target_tenant_id)
        target_row = await self._repo.get_active_membership_with_tenant(
            user_id=user.id, tenant_id=target_tenant_id
        )
        if target_row is None:
            raise NoTenantMembershipError("No active membership in target tenant")

        target_membership, target_tenant = target_row
        sliding_ttl = self._settings.icpe_jwt_refresh_ttl_seconds
        new_expires_at = min(now + timedelta(seconds=sliding_ttl), abs_deadline)
        cookie_max_age = max(1, min(sliding_ttl, int((new_expires_at - now).total_seconds())))

        raw_new_refresh = generate_opaque_token(32)
        new_csrf = generate_opaque_token(32)
        await self._repo.rotate_refresh_token(
            current_token=rt,
            new_token_hash=sha256_hex(raw_new_refresh),
            new_expires_at=new_expires_at,
            now=now,
            new_tenant_id=target_tenant.id,
            ip_prefix=ip_prefix,
            user_agent_hash=ua_hash,
        )
        access_token, expires_in = self._keyring.issue_access_token(
            user_id=user.id,
            tenant_id=target_tenant.id,
            role=target_membership.role,
            token_version=user.token_version,
            now=now,
        )
        await self._repo.add_security_event(
            event_type="auth.tenant.switched",
            tenant_id=target_tenant.id,
            user_id=user.id,
            ip_prefix=ip_prefix,
        )
        await self._repo.commit()
        await self._rate_limiter.invalidate_authz_cache(user_id=user.id)

        return IssuedAuthResult(
            payload=SwitchTenantResponse(
                access_token=access_token,
                expires_in=expires_in,
                csrf_token=new_csrf,
                active_tenant=_to_tenant_summary(target_membership, target_tenant),
            ),
            refresh_token=raw_new_refresh,
            csrf_token=new_csrf,
            cookie_max_age_seconds=cookie_max_age,
        )

    async def change_password(
        self,
        *,
        bearer_token: str | None,
        payload: PasswordChangeRequest,
        client_host: str | None,
    ) -> None:
        user, _m, active_tenant = await self._authenticate_bearer(bearer_token)
        # Fail-closed Redis check before any Argon2id verify/hash or DB mutation.
        await self._rate_limiter.check_password_change(user_id=user.id, client_ip=client_host)

        if payload.new_password == payload.current_password:
            raise PasswordPolicyError("New password must differ from current password.")

        current_valid = await self._hasher.verify_password(
            payload.current_password, user.password_hash
        )
        if not current_valid or user.password_hash is None:
            await self._repo.add_security_event(
                event_type="auth.password.change_failed",
                tenant_id=active_tenant.id,
                user_id=user.id,
                ip_prefix=extract_ip_prefix(client_host),
            )
            await self._repo.commit()
            raise InvalidCredentialsError("Current password is incorrect.")

        new_hash = await self._hasher.hash_password(payload.new_password)
        now = utcnow()
        await self._repo.update_user_password(user_id=user.id, password_hash=new_hash, now=now)
        await self._repo.revoke_all_user_refresh_tokens(
            user_id=user.id, reason="password_reset", now=now
        )
        await self._repo.add_security_event(
            event_type="auth.password.changed",
            tenant_id=active_tenant.id,
            user_id=user.id,
            ip_prefix=extract_ip_prefix(client_host),
        )
        await self._repo.commit()
        await self._rate_limiter.invalidate_authz_cache(user_id=user.id)

    async def accept_invitation(
        self,
        *,
        payload: InvitationAcceptRequest,
        client_host: str | None,
    ) -> InvitationAcceptResponse:
        token_hash = sha256_hex(payload.token)
        ip_prefix = extract_ip_prefix(client_host)

        # Fail-closed Redis rate limit before Argon2id hashing and DB lock.
        await self._rate_limiter.check_invitation_accept(
            client_ip=client_host, token_hash_prefix=token_hash
        )

        # Compute Argon2id outside DB row locks.
        password_hash = await self._hasher.hash_password(payload.password)
        now = utcnow()

        invitation = await self._repo.get_invitation_by_token_hash_for_update(token_hash)
        if invitation is None:
            raise InvitationNotFoundOrExpiredError("Invitation token is invalid or expired.")
        if invitation.accepted_at is not None or invitation.user_id is not None:
            raise InvitationConflictError("Invitation has already been accepted.")
        if _as_utc(invitation.expires_at) <= now:
            raise InvitationNotFoundOrExpiredError("Invitation token has expired.")

        await self._repo.set_tx_auth_context(tenant_id=invitation.tenant_id)
        tenant = await self._repo.get_tenant_by_id(invitation.tenant_id)
        if tenant is None or tenant.status != "active":
            raise InvitationNotFoundOrExpiredError("Invited tenant is unavailable.")

        try:
            user, membership = await self._repo.create_invited_user_and_membership(
                invitation=invitation,
                display_name=payload.display_name,
                password_hash=password_hash,
                now=now,
            )
        except IntegrityError as exc:
            await self._repo.rollback()
            raise InvitationConflictError(
                "An account for this invitation email already exists."
            ) from exc

        await self._repo.add_security_event(
            event_type="auth.invitation.accepted",
            tenant_id=invitation.tenant_id,
            user_id=user.id,
            email_hash=hash_email(user.email),
            ip_prefix=ip_prefix,
            details={"invitation_id": invitation.id, "role": membership.role},
        )
        await self._repo.commit()

        return InvitationAcceptResponse(
            user=_to_user_read(user),
            tenant_id=invitation.tenant_id,
            role=membership.role,
        )

    async def _authenticate_bearer(
        self, bearer_token: str | None
    ) -> tuple[User, TenantMembership, Tenant]:
        if not bearer_token or not bearer_token.lower().startswith("bearer "):
            raise InvalidCredentialsError("Authentication required")
        raw_jwt = bearer_token[7:].strip()
        try:
            claims = self._keyring.verify_access_token(raw_jwt)
        except TokenValidationError as exc:
            raise InvalidCredentialsError("Invalid or expired bearer token") from exc

        now = utcnow()
        await self._repo.set_tx_auth_context(user_id=claims.user_id, tenant_id=claims.tenant_id)
        user = await self._repo.get_user_by_id(claims.user_id)
        if (
            user is None
            or user.status != "active"
            or user.token_version != claims.token_version
            or (user.locked_until is not None and _as_utc(user.locked_until) > now)
        ):
            raise InvalidCredentialsError("Invalid or expired bearer token")

        membership_row = await self._repo.get_active_membership_with_tenant(
            user_id=claims.user_id, tenant_id=claims.tenant_id
        )
        if membership_row is None:
            raise InvalidCredentialsError("Tenant membership is not active")

        membership, tenant = membership_row
        return user, membership, tenant
