"""Hardened Ed25519 tenant authentication and authorization dependencies (AUTH-03)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.config import Settings, get_settings
from icpe.db.base import utcnow
from icpe.db.session import get_auth_db, get_db, tenant_session_scope
from icpe.repositories.auth import AuthRepository
from icpe.security.authz_cache import AuthzCache, CachedAuthzState, get_authz_cache
from icpe.security.tokens import Ed25519KeyRing, TokenValidationError, get_jwt_keyring


@dataclass(frozen=True, slots=True)
class TenantContext:
    """Verified server-side tenant & actor context. Never trusted from raw body/header spoof."""

    tenant_id: str
    actor: str
    role: str = "editor"
    user_id: str = ""


VALID_ROLES = frozenset({"owner", "admin", "editor", "viewer"})
ALL_ROLES = ("owner", "admin", "editor", "viewer")
ADMIN_ROLES = ("owner", "admin")
EDITOR_ROLES = ("owner", "admin", "editor")
OWNER_ONLY = ("owner",)


def require_roles(
    *allowed_roles: str, authoritative: bool = False
) -> Callable[..., Awaitable[TenantContext]]:
    """Build a FastAPI dependency that enforces a validated tenant role set."""
    if not allowed_roles or any(
        not isinstance(role, str) or role not in VALID_ROLES for role in allowed_roles
    ):
        raise ValueError("allowed_roles must contain one or more valid tenant roles")
    resolver = get_authoritative_tenant_context if authoritative else get_tenant_context

    async def dependency(ctx: TenantContext = Depends(resolver)) -> TenantContext:  # noqa: B008
        if ctx.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions for this operation",
            )
        return ctx

    return dependency


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


PASSWORD_CHANGE_REQUIRED_DETAIL = "Password change required before accessing workspace resources."
PASSWORD_CHANGE_REQUIRED_CODE = "password_change_required"


class PasswordChangeRequiredError(HTTPException):
    """Raised when an authenticated user must change their password before workspace access."""

    def __init__(self) -> None:
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=PASSWORD_CHANGE_REQUIRED_DETAIL,
        )
        self.code = PASSWORD_CHANGE_REQUIRED_CODE


async def _resolve_bearer_context(
    *,
    raw_token: str,
    keyring: Ed25519KeyRing,
    authz_cache: AuthzCache,
    auth_db: AsyncSession,
    authoritative: bool,
) -> TenantContext:
    try:
        claims = keyring.verify_access_token(raw_token)
    except TokenValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    if not authoritative:
        cached = await authz_cache.get(user_id=claims.user_id, tenant_id=claims.tenant_id)
        if cached is not None:
            if cached.token_version > claims.token_version:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid or expired bearer token",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            if cached.token_version == claims.token_version:
                if cached.user_status != "active" or cached.is_locked:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Invalid or expired bearer token",
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                if cached.tenant_status != "active" or cached.membership_status != "active":
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="No active tenant membership",
                    )
                if cached.must_change_password:
                    raise PasswordChangeRequiredError()
                return TenantContext(
                    tenant_id=claims.tenant_id,
                    actor=claims.user_id,
                    role=cached.role,
                    user_id=claims.user_id,
                )

    repo = AuthRepository(auth_db)
    try:
        await repo.set_tx_auth_context(user_id=claims.user_id, tenant_id=claims.tenant_id)
        user = await repo.get_user_by_id(claims.user_id)
        now = utcnow()
        if (
            user is None
            or user.status != "active"
            or user.token_version != claims.token_version
            or (user.locked_until is not None and _as_utc(user.locked_until) > now)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        membership_row = await repo.get_active_membership_with_tenant(
            user_id=claims.user_id, tenant_id=claims.tenant_id
        )
    except HTTPException:
        raise
    except (SQLAlchemyError, TimeoutError, OSError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authorization service unavailable",
            headers={"Retry-After": "1"},
        ) from exc

    if membership_row is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No active tenant membership",
        )

    membership, tenant = membership_row
    if not authoritative:
        await authz_cache.set(
            user_id=claims.user_id,
            tenant_id=claims.tenant_id,
            state=CachedAuthzState(
                user_status=user.status,
                token_version=user.token_version,
                tenant_status=tenant.status,
                membership_status=membership.status,
                role=membership.role,
                is_locked=False,
                must_change_password=user.must_change_password,
            ),
        )

    if user.must_change_password:
        raise PasswordChangeRequiredError()

    return TenantContext(
        tenant_id=tenant.id,
        actor=user.id,
        role=membership.role,
        user_id=user.id,
    )


async def _resolve_tenant_context(
    *,
    request: Request,
    settings: Settings,
    keyring: Ed25519KeyRing,
    authz_cache: AuthzCache,
    auth_db: AsyncSession,
    authorization: str | None,
    x_tenant_id: str | None,
    x_dev_user: str | None,
    authoritative: bool,
) -> TenantContext:
    if not authoritative:
        cached: TenantContext | None = getattr(request.state, "_verified_tenant_context", None)
        if isinstance(cached, TenantContext):
            return cached
    if settings.icpe_env == "production" and settings.icpe_auth_mode != "bearer_jwt":
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Insecure auth configuration in production",
        )

    if authorization is not None and authorization.strip():
        if not authorization.lower().startswith("bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        ctx = await _resolve_bearer_context(
            raw_token=authorization[7:].strip(),
            keyring=keyring,
            authz_cache=authz_cache,
            auth_db=auth_db,
            authoritative=authoritative,
        )
        request.state._verified_tenant_context = ctx
        return ctx

    if settings.icpe_auth_mode == "bearer_jwt":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Local development / isolated pytest fallback only (`ICPE_AUTH_MODE=dev_header`).
    tenant = (x_tenant_id or settings.icpe_default_tenant_id).strip()
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing tenant context",
        )
    actor = (x_dev_user or "dev-operator").strip() or "dev-operator"
    ctx = TenantContext(tenant_id=tenant, actor=actor, role="admin", user_id=actor)
    request.state._verified_tenant_context = ctx
    return ctx


async def get_tenant_context(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    keyring: Annotated[Ed25519KeyRing, Depends(get_jwt_keyring)],
    authz_cache: Annotated[AuthzCache, Depends(get_authz_cache)],
    auth_db: Annotated[AsyncSession, Depends(get_auth_db)],
    authorization: Annotated[str | None, Header()] = None,
    x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    x_dev_user: Annotated[str | None, Header(alias="X-Dev-User")] = None,
) -> TenantContext:
    """Resolve authenticated TenantContext with bounded Redis authz cache (`<= 30s` TTL)."""
    return await _resolve_tenant_context(
        request=request,
        settings=settings,
        keyring=keyring,
        authz_cache=authz_cache,
        auth_db=auth_db,
        authorization=authorization,
        x_tenant_id=x_tenant_id,
        x_dev_user=x_dev_user,
        authoritative=False,
    )


async def get_authoritative_tenant_context(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    keyring: Annotated[Ed25519KeyRing, Depends(get_jwt_keyring)],
    authz_cache: Annotated[AuthzCache, Depends(get_authz_cache)],
    auth_db: Annotated[AsyncSession, Depends(get_auth_db)],
    authorization: Annotated[str | None, Header()] = None,
    x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    x_dev_user: Annotated[str | None, Header(alias="X-Dev-User")] = None,
) -> TenantContext:
    """Resolve TenantContext authoritatively against PostgreSQL (`0s` cache staleness)."""
    ctx = await _resolve_tenant_context(
        request=request,
        settings=settings,
        keyring=keyring,
        authz_cache=authz_cache,
        auth_db=auth_db,
        authorization=authorization,
        x_tenant_id=x_tenant_id,
        x_dev_user=x_dev_user,
        authoritative=True,
    )
    request.state._verified_tenant_context = ctx
    return ctx


async def get_tenant_db(
    ctx: Annotated[TenantContext, Depends(get_tenant_context)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AsyncIterator[AsyncSession]:
    cleaned = ctx.tenant_id.strip()
    if not cleaned:
        raise HTTPException(status_code=403, detail="Missing verified tenant context")
    async with tenant_session_scope(db, cleaned):
        yield db
