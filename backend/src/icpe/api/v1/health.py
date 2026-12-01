"""Health, liveness, and readiness endpoints."""

from __future__ import annotations

import contextlib
from typing import Annotated

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_nine_router
from icpe.config import Settings, get_settings
from icpe.db import get_db
from icpe.db.base import utcnow
from icpe.integrations import NineRouterAdapter
from icpe.schemas.common import HealthResponse, LivenessResponse

router = APIRouter(tags=["health"])


@router.get("/health/live", response_model=LivenessResponse)
async def liveness_check() -> LivenessResponse:
    """Process liveness probe; verifies the API process can serve HTTP requests."""
    return LivenessResponse(status="alive", timestamp=utcnow())


@router.get(
    "/health",
    response_model=HealthResponse,
    responses={503: {"model": HealthResponse, "description": "Database or Redis unavailable"}},
)
@router.get(
    "/health/ready",
    response_model=HealthResponse,
    responses={503: {"model": HealthResponse, "description": "Database or Redis unavailable"}},
)
async def readiness_check(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    nine_router: Annotated[NineRouterAdapter, Depends(get_nine_router)],
) -> HealthResponse:
    """Readiness probe; requires both PostgreSQL and Redis to be reachable."""
    db_status = "ok"
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        db_status = "error"

    redis_status = "unavailable"
    client: aioredis.Redis | None = None
    try:
        client = aioredis.from_url(
            settings.redis_url,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
        )
        await client.ping()
        redis_status = "ok"
    except Exception:
        redis_status = "unavailable"
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                await client.aclose()

    all_ready = db_status == "ok" and redis_status == "ok"
    if not all_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="ok" if all_ready else "degraded",
        database=db_status,
        redis=redis_status,
        nine_router_configured=nine_router.is_configured,
        timestamp=utcnow(),
    )
