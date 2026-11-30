"""Provider-agnostic adapter protocols and integration DTOs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from icpe.repositories.content import DiscoveredPageInput


@dataclass(slots=True)
class ConnectionCheckResult:
    ok: bool
    provider: str
    message: str
    details: dict[str, Any]


@dataclass(slots=True)
class GscPerformanceRow:
    query: str
    page_url: str | None
    metric_date: date
    clicks: int
    impressions: int
    ctr_percent: float
    position: float


@dataclass(slots=True)
class SearchVolumeQuote:
    keyword: str
    monthly_volume: int
    source: str


class CMSAdapter(Protocol):
    async def test_connection(self) -> ConnectionCheckResult: ...
    async def fetch_content(self, *, include_drafts: bool = False) -> list[DiscoveredPageInput]: ...


class SearchConsoleAdapter(Protocol):
    async def test_connection(self, property_uri: str) -> ConnectionCheckResult: ...
    async def fetch_performance(
        self, property_uri: str, start_date: date, end_date: date
    ) -> list[GscPerformanceRow]: ...


class SearchVolumeProvider(Protocol):
    provider_name: str

    async def fetch_volumes(
        self, keywords: list[str], locale: str = "fa-IR"
    ) -> dict[str, SearchVolumeQuote]: ...


class LLMGatewayAdapter(Protocol):
    @property
    def is_configured(self) -> bool: ...
    async def complete_json(
        self, *, system_prompt: str, user_prompt: str
    ) -> dict[str, Any] | None: ...
