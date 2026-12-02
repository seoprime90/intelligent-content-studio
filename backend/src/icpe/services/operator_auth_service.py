"""Safe operator workflows for initial admin bootstrap and password resets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from icpe.config import Settings, get_settings
from icpe.db.auth_models import TenantMembership
from icpe.db.session import get_auth_session_factory
from icpe.repositories.auth import AuthRepository
from icpe.security.authz_cache import AuthzCache
from icpe.security.passwords import (
    BoundedArgon2idHasher,
    PasswordPolicyError,
    validate_password_for_creation,
)
from icpe.security.tokens import hash_email


class OperatorAuthError(Exception):
    """Base class for safe operator-facing authentication errors."""


class BootstrapValidationError(OperatorAuthError):
    pass


class BootstrapConflictError(OperatorAuthError):
    pass


class PasswordResetError(OperatorAuthError):
    pass


class PasswordResetValidationError(PasswordResetError):
    pass


class PasswordResetAccountError(PasswordResetError):
    pass


@dataclass(frozen=True, slots=True)
class BootstrapAdminResult:
    tenant_id: str
    user_id: str
    email: str
    created: bool
    ensured: bool


@dataclass(frozen=True, slots=True)
class ResetPasswordResult:
    user_id: str
    token_version: int
    revoked_sessions: int


class OperatorAuthService:
    def __init__(
        self,
        settings: Settings | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        hasher: BoundedArgon2idHasher | None = None,
        authz_cache: AuthzCache | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._session_factory = session_factory or get_auth_session_factory()
        self._hasher = hasher or BoundedArgon2idHasher.from_settings(self._settings)
        self._owns_hasher = hasher is None
        self._cache = authz_cache or AuthzCache.from_settings(self._settings)
        self._owns_cache = authz_cache is None

    async def __aenter__(self) -> OperatorAuthService:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_hasher:
            await self._hasher.aclose()
        if self._owns_cache:
            await self._cache.aclose()

    @staticmethod
    def _email(email: str, error_type: type[OperatorAuthError]) -> str:
        normalized = email.strip().lower() if isinstance(email, str) else ""
        if not normalized or "@" not in normalized or len(normalized) > 320:
            raise error_type("A valid email address is required.")
        return normalized

    @classmethod
    def _bootstrap_inputs(cls, email: str, tenant_id: str, tenant_name: str) -> str:
        normalized = cls._email(email, BootstrapValidationError)
        if not tenant_id.strip() or len(tenant_id.strip()) > 64:
            raise BootstrapValidationError("Tenant ID must be between 1 and 64 characters.")
        if not tenant_name.strip() or len(tenant_name.strip()) > 200:
            raise BootstrapValidationError("Tenant name must be between 1 and 200 characters.")
        return normalized

    async def _evaluate_bootstrap(
        self, repo: AuthRepository, *, email: str, tenant_id: str, ensure: bool
    ) -> tuple[Literal["create", "noop_ensured"], str | None]:
        tenant = await repo.get_tenant_for_update(tenant_id)
        user = await repo.get_user_by_email_for_update(email)
        if not ensure:
            if tenant is not None or user is not None:
                raise BootstrapConflictError("Bootstrap conflicts with existing account state.")
            return "create", None
        if tenant is None and user is None:
            return "create", None
        if tenant is None or user is None:
            raise BootstrapConflictError("Bootstrap conflicts with existing account state.")
        tenant_members = await repo.list_tenant_memberships_for_update(tenant_id)
        user_members = await repo.list_user_memberships_for_update(user.id)
        active_owners = [m for m in tenant_members if m.status == "active" and m.role == "owner"]
        own_active_owner = [
            m
            for m in tenant_members
            if m.user_id == user.id and m.status == "active" and m.role == "owner"
        ]
        if (
            tenant.status == "active"
            and user.status == "active"
            and user.password_hash is not None
            and len(active_owners) == 1
            and len(own_active_owner) == 1
            and all(m.tenant_id == tenant_id for m in user_members)
        ):
            return "noop_ensured", user.id
        raise BootstrapConflictError("Bootstrap conflicts with existing account state.")

    async def inspect_bootstrap_admin(
        self, *, email: str, tenant_id: str, tenant_name: str, ensure: bool
    ) -> Literal["create", "noop_ensured"]:
        normalized = self._bootstrap_inputs(email, tenant_id, tenant_name)
        clean_tenant_id = tenant_id.strip()
        async with self._session_factory() as session:
            repo = AuthRepository(session)
            try:
                await repo.set_tx_auth_context(tenant_id=clean_tenant_id)
                await repo.acquire_tenant_bootstrap_lock(clean_tenant_id)
                result, _ = await self._evaluate_bootstrap(
                    repo, email=normalized, tenant_id=clean_tenant_id, ensure=ensure
                )
                await session.rollback()
                return result
            except Exception:
                await session.rollback()
                raise

    async def bootstrap_admin(
        self,
        *,
        email: str,
        tenant_id: str,
        tenant_name: str,
        password: str,
        display_name: str | None = None,
        ensure: bool = False,
    ) -> BootstrapAdminResult:
        normalized = self._bootstrap_inputs(email, tenant_id, tenant_name)
        try:
            validate_password_for_creation(password)
        except PasswordPolicyError as exc:
            raise BootstrapValidationError(str(exc)) from None
        clean_tenant_id = tenant_id.strip()
        clean_name = tenant_name.strip()
        name = (display_name or normalized).strip()
        if len(name) > 200 or not name:
            raise BootstrapValidationError("Display name must be between 1 and 200 characters.")
        async with self._session_factory() as session:
            repo = AuthRepository(session)
            try:
                await repo.set_tx_auth_context(tenant_id=clean_tenant_id)
                await repo.acquire_tenant_bootstrap_lock(clean_tenant_id)
                pre_state, existing_user_id = await self._evaluate_bootstrap(
                    repo, email=normalized, tenant_id=clean_tenant_id, ensure=ensure
                )
                await session.rollback()
                if pre_state == "noop_ensured":
                    if existing_user_id is None:
                        raise BootstrapConflictError(
                            "Bootstrap conflicts with existing account state."
                        )
                    return BootstrapAdminResult(
                        clean_tenant_id, existing_user_id, normalized, False, True
                    )
            except Exception:
                await session.rollback()
                raise
        password_hash = await self._hasher.hash_password(password)
        async with self._session_factory() as session:
            repo = AuthRepository(session)
            try:
                async with session.begin():
                    await repo.set_tx_auth_context(tenant_id=clean_tenant_id)
                    await repo.acquire_tenant_bootstrap_lock(clean_tenant_id)
                    state, existing_user_id = await self._evaluate_bootstrap(
                        repo, email=normalized, tenant_id=clean_tenant_id, ensure=ensure
                    )
                    if state == "noop_ensured":
                        if existing_user_id is None:
                            raise BootstrapConflictError(
                                "Bootstrap conflicts with existing account state."
                            )
                        return BootstrapAdminResult(
                            clean_tenant_id, existing_user_id, normalized, False, True
                        )
                    tenant, user, _ = await repo.create_tenant_and_owner(
                        tenant_id=clean_tenant_id,
                        tenant_name=clean_name,
                        email=normalized,
                        display_name=name,
                        password_hash=password_hash,
                        now=datetime.now(UTC),
                    )
                    await repo.add_security_event(
                        event_type="auth.admin.bootstrapped",
                        tenant_id=tenant.id,
                        user_id=user.id,
                        email_hash=hash_email(normalized),
                        details={"role": "owner", "tenant_id": clean_tenant_id},
                    )
                return BootstrapAdminResult(clean_tenant_id, user.id, normalized, True, False)
            except IntegrityError:
                await session.rollback()
                raise BootstrapConflictError(
                    "Bootstrap conflicts with existing account state."
                ) from None
            except Exception:
                await session.rollback()
                raise

    async def reset_password(
        self,
        *,
        email: str,
        operator: str,
        reason: str,
        new_password: str,
        must_change_password: bool = True,
    ) -> ResetPasswordResult:
        normalized = self._email(email, PasswordResetValidationError)
        operator, reason = operator.strip(), reason.strip()
        if not operator or len(operator) > 128:
            raise PasswordResetValidationError("Operator must be between 1 and 128 characters.")
        if not reason or len(reason) > 500:
            raise PasswordResetValidationError("Reason must be between 1 and 500 characters.")
        try:
            validate_password_for_creation(new_password)
        except PasswordPolicyError as exc:
            raise PasswordResetValidationError(str(exc)) from None
        now = datetime.now(UTC)
        user_id: str | None = None
        audit_tenant_id: str | None = None
        token_version = 0
        revoked_sessions = 0
        memberships: list[TenantMembership] = []
        async with self._session_factory() as session:
            repo = AuthRepository(session)
            try:
                async with session.begin():
                    user = await repo.get_user_by_email_for_update(normalized)
                    if user is None:
                        await repo.add_security_event(
                            event_type="auth.password.operator_reset_failed",
                            email_hash=hash_email(normalized),
                            details={
                                "operator": operator,
                                "reason": reason,
                                "outcome": "account_not_found",
                            },
                        )
                    else:
                        password_hash = await self._hasher.hash_password(new_password)
                        user_id = user.id
                        token_version = await repo.update_user_password(
                            user_id=user.id,
                            password_hash=password_hash,
                            now=now,
                            must_change_password=must_change_password,
                        )
                        revoked_sessions = await repo.revoke_all_user_refresh_tokens(
                            user_id=user.id, reason="password_reset", now=now
                        )
                        memberships = await repo.list_user_memberships(user.id)
                        selected = next((m for m in memberships if m.is_default), None)
                        if selected is None and memberships:
                            selected = memberships[0]
                        audit_tenant_id = selected.tenant_id if selected else None
                        await repo.add_security_event(
                            event_type="auth.password.operator_reset",
                            tenant_id=audit_tenant_id,
                            user_id=user.id,
                            email_hash=hash_email(user.email),
                            details={
                                "operator": operator,
                                "reason": reason,
                                "must_change_password": must_change_password,
                                "token_version": token_version,
                            },
                        )
                if user_id is None:
                    raise PasswordResetAccountError(
                        "Password reset failed. Verify account eligibility and try again."
                    )
            except PasswordResetAccountError:
                raise
            except Exception:
                await session.rollback()
                raise
        await self._cache.invalidate_user(
            user_id=user_id,
            tenant_ids=[m.tenant_id for m in memberships],
        )
        return ResetPasswordResult(user_id, token_version, revoked_sessions)
