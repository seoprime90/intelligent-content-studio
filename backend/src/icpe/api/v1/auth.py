"""Internal authentication HTTP endpoints (`/api/v1/auth/*`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from icpe.api.deps import get_auth_service
from icpe.config import Settings, get_settings
from icpe.schemas.auth import (
    AuthMeResponse,
    InvitationAcceptRequest,
    InvitationAcceptResponse,
    LoginRequest,
    LoginResponse,
    PasswordChangeRequest,
    RefreshResponse,
    SwitchTenantRequest,
    SwitchTenantResponse,
)
from icpe.schemas.tenants import PendingInvitationRead
from icpe.security.auth import (
    PASSWORD_CHANGE_REQUIRED_CODE,
    PASSWORD_CHANGE_REQUIRED_DETAIL,
    PasswordChangeRequiredError,
)
from icpe.security.csrf import (
    REFRESH_COOKIE_NAME,
    CsrfValidationError,
    clear_auth_cookies,
    set_auth_cookies,
    validate_double_submit_csrf,
    validate_origin_or_referer,
)
from icpe.security.passwords import PasswordHasherOverloadedError, PasswordPolicyError
from icpe.security.rate_limit import RateLimiterUnavailableError, RateLimitExceededError
from icpe.services.auth_service import (
    AuthService,
    InvalidCredentialsError,
    InvitationConflictError,
    InvitationNotFoundOrExpiredError,
    NoTenantMembershipError,
    RefreshRaceRetryError,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_host(request: Request) -> str | None:
    return request.client.host if request.client is not None else None


def _error_response(
    status_code: int,
    detail: str,
    *,
    headers: dict[str, str] | None = None,
    code: str | None = None,
) -> JSONResponse:
    content: dict[str, str] = {"detail": detail}
    if code is not None:
        content["code"] = code
    return JSONResponse(status_code=status_code, content=content, headers=headers)


def handle_common_auth_exception(
    exc: Exception,
    *,
    settings: Settings,
) -> JSONResponse | None:
    if isinstance(exc, CsrfValidationError):
        return _error_response(status.HTTP_403_FORBIDDEN, str(exc))
    if isinstance(exc, RateLimitExceededError):
        return _error_response(
            status.HTTP_429_TOO_MANY_REQUESTS,
            str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )
    if isinstance(exc, (RateLimiterUnavailableError, PasswordHasherOverloadedError)):
        return _error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            str(exc),
            headers={"Retry-After": "1"},
        )
    if isinstance(exc, (SQLAlchemyTimeoutError, TimeoutError)):
        return _error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Authentication service temporarily saturated.",
            headers={"Retry-After": "1"},
        )
    if isinstance(exc, DBAPIError):
        sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", None)
        if sqlstate in ("55P03", "57014"):
            return _error_response(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Authentication database temporarily busy.",
                headers={"Retry-After": "1"},
            )
    if isinstance(exc, PasswordPolicyError):
        return _error_response(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
    if isinstance(exc, PasswordChangeRequiredError):
        return _error_response(
            status.HTTP_403_FORBIDDEN,
            PASSWORD_CHANGE_REQUIRED_DETAIL,
            code=PASSWORD_CHANGE_REQUIRED_CODE,
        )
    if isinstance(exc, NoTenantMembershipError):
        return _error_response(status.HTTP_403_FORBIDDEN, str(exc))
    if isinstance(exc, RefreshRaceRetryError):
        # Strictly preserve existing cookies on 409 refresh_race_retry.
        return _error_response(
            status.HTTP_409_CONFLICT,
            str(exc),
            code="refresh_race_retry",
        )
    if isinstance(exc, InvalidCredentialsError):
        resp = _error_response(
            status.HTTP_401_UNAUTHORIZED,
            str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        )
        if exc.clear_cookies:
            clear_auth_cookies(resp, settings=settings)
        return resp
    if isinstance(exc, InvitationNotFoundOrExpiredError):
        return _error_response(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, InvitationConflictError):
        return _error_response(status.HTTP_409_CONFLICT, str(exc))
    return None


@router.post("/login", response_model=LoginResponse)
async def login(
    request: Request,
    response: Response,
    payload: LoginRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> LoginResponse | JSONResponse:
    try:
        validate_origin_or_referer(request, settings)
        result = await auth_service.login(
            payload=payload,
            client_host=_client_host(request),
            user_agent=request.headers.get("user-agent"),
        )
    except Exception as exc:
        handled = handle_common_auth_exception(exc, settings=settings)
        if handled is not None:
            return handled
        raise

    set_auth_cookies(
        response,
        settings=settings,
        refresh_token=result.refresh_token,
        csrf_token=result.csrf_token,
        max_age_seconds=result.cookie_max_age_seconds,
    )
    return result.payload


@router.post("/refresh", response_model=RefreshResponse)
async def refresh_session(
    request: Request,
    response: Response,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RefreshResponse | JSONResponse:
    try:
        validate_double_submit_csrf(request, settings)
        result = await auth_service.refresh(
            raw_refresh_token=request.cookies.get(REFRESH_COOKIE_NAME),
            client_host=_client_host(request),
            user_agent=request.headers.get("user-agent"),
        )
    except Exception as exc:
        handled = handle_common_auth_exception(exc, settings=settings)
        if handled is not None:
            return handled
        raise

    set_auth_cookies(
        response,
        settings=settings,
        refresh_token=result.refresh_token,
        csrf_token=result.csrf_token,
        max_age_seconds=result.cookie_max_age_seconds,
    )
    return result.payload


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    try:
        validate_double_submit_csrf(request, settings)
        await auth_service.logout(
            raw_refresh_token=request.cookies.get(REFRESH_COOKIE_NAME),
            client_host=_client_host(request),
        )
    except Exception as exc:
        handled = handle_common_auth_exception(exc, settings=settings)
        if handled is not None:
            return handled
        raise

    out = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_auth_cookies(out, settings=settings)
    return out


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    request: Request,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> Response:
    try:
        await auth_service.logout_all(
            bearer_token=authorization,
            client_host=_client_host(request),
        )
    except Exception as exc:
        handled = handle_common_auth_exception(exc, settings=settings)
        if handled is not None:
            return handled
        raise

    out = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_auth_cookies(out, settings=settings)
    return out


@router.get("/me", response_model=AuthMeResponse)
async def get_me(
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> AuthMeResponse | JSONResponse:
    try:
        return await auth_service.get_me(bearer_token=authorization)
    except Exception as exc:
        handled = handle_common_auth_exception(exc, settings=settings)
        if handled is not None:
            return handled
        raise


@router.get("/invitations", response_model=list[PendingInvitationRead])
async def list_pending_invitations(
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> list[PendingInvitationRead] | JSONResponse:
    try:
        return await auth_service.list_pending_invitations(authorization)
    except Exception as exc:
        handled = handle_common_auth_exception(exc, settings=settings)
        if handled is not None:
            return handled
        raise


@router.post("/switch-tenant", response_model=SwitchTenantResponse)
async def switch_tenant(
    request: Request,
    response: Response,
    payload: SwitchTenantRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> SwitchTenantResponse | JSONResponse:
    try:
        validate_double_submit_csrf(request, settings)
        result = await auth_service.switch_tenant(
            bearer_token=authorization,
            target_tenant_id=payload.tenant_id,
            raw_refresh_token=request.cookies.get(REFRESH_COOKIE_NAME),
            client_host=_client_host(request),
            user_agent=request.headers.get("user-agent"),
        )
    except Exception as exc:
        handled = handle_common_auth_exception(exc, settings=settings)
        if handled is not None:
            return handled
        raise

    set_auth_cookies(
        response,
        settings=settings,
        refresh_token=result.refresh_token,
        csrf_token=result.csrf_token,
        max_age_seconds=result.cookie_max_age_seconds,
    )
    return result.payload


@router.post("/password/change", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    request: Request,
    payload: PasswordChangeRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> Response:
    try:
        await auth_service.change_password(
            bearer_token=authorization,
            payload=payload,
            client_host=_client_host(request),
        )
    except Exception as exc:
        handled = handle_common_auth_exception(exc, settings=settings)
        if handled is not None:
            return handled
        raise

    out = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_auth_cookies(out, settings=settings)
    return out


@router.post(
    "/invitations/accept",
    response_model=InvitationAcceptResponse,
    status_code=status.HTTP_201_CREATED,
)
async def accept_invitation(
    request: Request,
    payload: InvitationAcceptRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> InvitationAcceptResponse | JSONResponse:
    try:
        return await auth_service.accept_invitation(
            payload=payload,
            client_host=_client_host(request),
        )
    except Exception as exc:
        handled = handle_common_auth_exception(exc, settings=settings)
        if handled is not None:
            return handled
        raise
