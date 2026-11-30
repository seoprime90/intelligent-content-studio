"""Tenant-aware authentication and authorization dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException, status

from icpe.config import Settings, get_settings


@dataclass(frozen=True, slots=True)
class TenantContext:
    """Verified server-side tenant & actor context. Never trusted from raw body fields."""

    tenant_id: str
    actor: str
    role: str = "editor"


def get_tenant_context(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
    x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    x_dev_user: Annotated[str | None, Header(alias="X-Dev-User")] = None,
) -> TenantContext:
    """Resolve authenticated TenantContext.

    - In `bearer_jwt` mode: requires a valid Bearer JWT containing `tenant_id` and `sub`.
    - In `dev_header` mode (local dev/test only): accepts Bearer JWT if provided,
      otherwise allows `X-Tenant-Id` (defaulting to `icpe_default_tenant_id`).
      In production (`icpe_env == "production"`), `dev_header` is rejected.
    """
    if settings.icpe_env == "production" and settings.icpe_auth_mode != "bearer_jwt":
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Insecure auth configuration in production",
        )

    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        try:
            payload = jwt.decode(
                token,
                settings.icpe_jwt_secret,
                algorithms=[settings.icpe_jwt_algorithm],
            )
        except jwt.PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired bearer token",
            ) from exc
        tenant_id = payload.get("tenant_id")
        sub = payload.get("sub")
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token missing tenant_id claim",
            )
        return TenantContext(
            tenant_id=tenant_id.strip(),
            actor=str(sub or "jwt-user"),
            role=str(payload.get("role", "editor")),
        )

    if settings.icpe_auth_mode == "bearer_jwt":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    tenant = (x_tenant_id or settings.icpe_default_tenant_id).strip()
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing tenant context",
        )
    actor = (x_dev_user or "dev-operator").strip()
    return TenantContext(tenant_id=tenant, actor=actor, role="admin")
