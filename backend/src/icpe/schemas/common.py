"""Common Pydantic schemas."""

from __future__ import annotations

from datetime import datetime
from typing import TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PaginatedResponse[T](BaseModel):
    items: list[T]
    total: int
    page: int = 1
    page_size: int = 25


class SearchVolumeRead(BaseModel):
    value: int
    source: str


class LivenessResponse(BaseModel):
    status: str = "alive"
    service: str = "icpe-api"
    version: str = "0.1.0"
    timestamp: datetime = Field(...)


class HealthResponse(BaseModel):
    status: str
    service: str = "icpe-api"
    version: str = "0.1.0"
    database: str
    redis: str
    nine_router_configured: bool
    timestamp: datetime = Field(...)
