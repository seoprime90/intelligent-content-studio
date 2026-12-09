"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError

from icpe.api.router import api_v1_router
from icpe.config import get_settings
from icpe.db import dispose_engine
from icpe.repositories import EntityNotFoundError, ValidationConflictError
from icpe.security.auth import (
    PASSWORD_CHANGE_REQUIRED_CODE,
    PASSWORD_CHANGE_REQUIRED_DETAIL,
    PasswordChangeRequiredError,
)

_SENSITIVE_VALIDATION_FIELDS = frozenset(
    {
        "password",
        "initial_password",
        "current_password",
        "new_password",
        "token",
        "raw_token",
        "secret",
    }
)


def _sanitize_validation_errors(errors: Sequence[Any]) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    for err in errors:
        copy = dict(err)
        loc = copy.get("loc")
        if (
            isinstance(loc, (tuple, list))
            and any(
                isinstance(part, str) and part.lower() in _SENSITIVE_VALIDATION_FIELDS
                for part in loc
            )
            and "input" in copy
        ):
            copy["input"] = "[redacted]"
        sanitized.append(copy)
    return sanitized


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    limiter = getattr(app.state, "auth_rate_limiter", None)
    if limiter is not None:
        await limiter.aclose()
        app.state.auth_rate_limiter = None
    authz_cache = getattr(app.state, "authz_cache", None)
    if authz_cache is not None:
        await authz_cache.aclose()
        app.state.authz_cache = None
    hasher = getattr(app.state, "password_hasher", None)
    if hasher is not None:
        await hasher.aclose()
        app.state.password_hasher = None
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="ICPE SEO Intelligence API",
        version="0.1.0",
        description=(
            "Intelligent Content Production Engine (ICPE) — Multi-site SEO Intelligence Backend"
        ),
        lifespan=lifespan,
    )

    cors_regex = (
        r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
        if settings.icpe_env in ("development", "test")
        else None
    )
    allowed_headers = (
        ["Authorization", "Content-Type", "X-CSRF-Token", "X-Request-Id"]
        if settings.icpe_env in ("production", "staging")
        else [
            "Authorization",
            "Content-Type",
            "X-CSRF-Token",
            "X-Request-Id",
            "X-Tenant-Id",
            "X-Dev-User",
        ]
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_origin_regex=cors_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=allowed_headers,
    )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        _req: Request, exc: RequestValidationError
    ) -> JSONResponse:
        safe_errors = _sanitize_validation_errors(exc.errors())
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": jsonable_encoder(safe_errors)},
        )

    @app.exception_handler(EntityNotFoundError)
    async def not_found_handler(_req: Request, exc: EntityNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(ValidationConflictError)
    async def conflict_handler(_req: Request, exc: ValidationConflictError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})

    @app.exception_handler(DBAPIError)
    async def dbapi_lock_conflict_handler(_req: Request, exc: DBAPIError) -> JSONResponse:
        sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        if sqlstate in ("55P03", "40P01"):
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={
                    "detail": "Concurrent workflow or domain lock conflict; please retry.",
                    "code": "lock_conflict" if sqlstate == "55P03" else "deadlock_conflict",
                },
            )
        raise exc

    @app.exception_handler(PasswordChangeRequiredError)
    async def password_change_required_handler(
        _req: Request, _exc: PasswordChangeRequiredError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "detail": PASSWORD_CHANGE_REQUIRED_DETAIL,
                "code": PASSWORD_CHANGE_REQUIRED_CODE,
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_req: Request, _exc: Exception) -> JSONResponse:
        # Caught inside CORSMiddleware so unexpected 500s still return CORS headers safely
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error"},
        )

    app.include_router(api_v1_router)
    return app


app = create_app()
