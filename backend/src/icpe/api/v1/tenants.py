"""Tenant member and invitation governance endpoints."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import (
    get_auth_service,
    get_tenant_governance_service,
    get_tenant_settings_service,
)
from icpe.api.v1.auth import handle_common_auth_exception
from icpe.config import get_settings
from icpe.schemas.tenant_settings import TenantSettingsRead, TenantSettingsUpdateRequest
from icpe.schemas.tenants import (
    ExistingInvitationAcceptResponse,
    TenantInvitationCreateRequest,
    TenantInvitationCreateResponse,
    TenantInvitationRead,
    TenantMemberProvisionRequest,
    TenantMemberRead,
    TenantMemberUpdateRequest,
)
from icpe.security import ADMIN_ROLES, ALL_ROLES, TenantContext, get_tenant_db, require_roles
from icpe.services.auth_service import AuthService
from icpe.services.tenant_governance_service import TenantGovernanceService
from icpe.services.tenant_settings_service import (
    TenantSettingsService,
    TenantSettingsValidationError,
)

router = APIRouter(prefix="/tenants", tags=["tenant-governance"])


def _common_auth_errors[F: Callable[..., Any]](fn: F) -> F:
    @wraps(fn)
    async def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:
            result = handle_common_auth_exception(exc, settings=get_settings())
            if result is not None:
                return result
            raise

    return wrapped  # type: ignore[return-value]


_AdminContext = Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))]


def _client_host(request: Request) -> str | None:
    return request.client.host if request.client is not None else None


@router.get("/members", response_model=list[TenantMemberRead])
@_common_auth_errors
async def list_members(
    ctx: _AdminContext,
    service: Annotated[TenantGovernanceService, Depends(get_tenant_governance_service)],
    status_filter: Annotated[
        Literal["active", "invited", "suspended"] | None, Query(alias="status")
    ] = None,
) -> list[TenantMemberRead]:
    return await service.list_members(ctx, status_filter=status_filter)


@router.post("/members", response_model=TenantMemberRead, status_code=status.HTTP_201_CREATED)
@_common_auth_errors
async def provision_member(
    request: Request,
    payload: TenantMemberProvisionRequest,
    ctx: _AdminContext,
    service: Annotated[TenantGovernanceService, Depends(get_tenant_governance_service)],
) -> TenantMemberRead:
    return await service.provision_member(ctx, payload, client_host=_client_host(request))


@router.patch("/members/{user_id}", response_model=TenantMemberRead)
@_common_auth_errors
async def update_member(
    request: Request,
    user_id: str,
    payload: TenantMemberUpdateRequest,
    ctx: _AdminContext,
    service: Annotated[TenantGovernanceService, Depends(get_tenant_governance_service)],
) -> TenantMemberRead:
    return await service.update_member(ctx, user_id, payload, client_host=_client_host(request))


@router.delete("/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
@_common_auth_errors
async def delete_member(
    request: Request,
    user_id: str,
    ctx: _AdminContext,
    service: Annotated[TenantGovernanceService, Depends(get_tenant_governance_service)],
) -> Response:
    await service.delete_member(ctx, user_id, client_host=_client_host(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/invitations", response_model=list[TenantInvitationRead])
@_common_auth_errors
async def list_invitations(
    ctx: _AdminContext,
    service: Annotated[TenantGovernanceService, Depends(get_tenant_governance_service)],
) -> list[TenantInvitationRead]:
    return await service.list_invitations(ctx)


@router.post(
    "/invitations",
    response_model=TenantInvitationCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
@_common_auth_errors
async def create_invitation(
    request: Request,
    payload: TenantInvitationCreateRequest,
    ctx: _AdminContext,
    service: Annotated[TenantGovernanceService, Depends(get_tenant_governance_service)],
) -> TenantInvitationCreateResponse:
    return await service.create_invitation(
        ctx, payload, client_ip=_client_host(request), client_host=_client_host(request)
    )


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
@_common_auth_errors
async def revoke_invitation(
    request: Request,
    invitation_id: str,
    ctx: _AdminContext,
    service: Annotated[TenantGovernanceService, Depends(get_tenant_governance_service)],
) -> Response:
    await service.revoke_invitation(ctx, invitation_id, client_host=_client_host(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/invitations/{invitation_id}/resend", response_model=TenantInvitationCreateResponse)
@_common_auth_errors
async def resend_invitation(
    request: Request,
    invitation_id: str,
    ctx: _AdminContext,
    service: Annotated[TenantGovernanceService, Depends(get_tenant_governance_service)],
) -> TenantInvitationCreateResponse:
    return await service.resend_invitation(
        ctx, invitation_id, client_ip=_client_host(request), client_host=_client_host(request)
    )


@router.post("/invitations/{invitation_id}/accept", response_model=ExistingInvitationAcceptResponse)
@_common_auth_errors
async def accept_existing_invitation(
    request: Request,
    invitation_id: str,
    service: Annotated[TenantGovernanceService, Depends(get_tenant_governance_service)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    authorization: Annotated[str | None, Header()] = None,
) -> ExistingInvitationAcceptResponse:
    user = await auth_service.authenticate_identity(authorization)
    return await service.accept_invitation(
        user.id, invitation_id, client_host=_client_host(request)
    )


@router.get("/settings", response_model=TenantSettingsRead)
@_common_auth_errors
async def get_tenant_settings(
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[TenantSettingsService, Depends(get_tenant_settings_service)],
) -> TenantSettingsRead:
    return await service.get_settings(db, tenant_id=ctx.tenant_id)


@router.patch("/settings", response_model=TenantSettingsRead)
@_common_auth_errors
async def update_tenant_settings(
    payload: TenantSettingsUpdateRequest,
    ctx: _AdminContext,
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[TenantSettingsService, Depends(get_tenant_settings_service)],
) -> TenantSettingsRead:
    try:
        return await service.update_settings(db, tenant_id=ctx.tenant_id, payload=payload)
    except TenantSettingsValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
