"""Health & readiness endpoints."""

from __future__ import annotations

from typing import Annotated

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_nine_router
from icpe.config import Settings, get_settings
from icpe.db import get_db
from icpe.db.base import utcnow
from icpe.integrations import NineRouterAdapter
from icpe.schemas.common import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health_check(
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    nine_router: Annotated[NineRouterAdapter, Depends(get_nine_router)],
) -> HealthResponse:
    db_status = "ok"
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        db_status = "error"

    redis_status = "not_checked"
    try:
        r = aioredis.from_url(settings.redis_url, socket_connect_timeout=1.0)
        await r.ping()
        await r.aclose()
        redis_status = "ok"
    except Exception:
        redis_status = "unavailable"

    overall = "ok" if db_status == "ok" else "degraded"
    return HealthResponse(
        status=overall,
        database=db_status,
        redis=redis_status,
        nine_router_configured=nine_router.is_configured,
        timestamp=utcnow(),
    )
