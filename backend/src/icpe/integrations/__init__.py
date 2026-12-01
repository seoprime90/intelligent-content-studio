"""Integration adapters package."""

from icpe.integrations.gsc import GoogleSearchConsoleAdapter
from icpe.integrations.interfaces import (
    CMSAdapter,
    ConnectionCheckResult,
    GscPerformanceRow,
    LLMGatewayAdapter,
    SearchConsoleAdapter,
    SearchVolumeProvider,
    SearchVolumeQuote,
)
from icpe.integrations.nine_router import NineRouterAdapter
from icpe.integrations.volume import NullSearchVolumeProvider
from icpe.integrations.wordpress import WordPressRestAdapter, parse_rankmath_head_html

__all__ = [
    "CMSAdapter",
    "ConnectionCheckResult",
    "GoogleSearchConsoleAdapter",
    "GscPerformanceRow",
    "LLMGatewayAdapter",
    "NineRouterAdapter",
    "NullSearchVolumeProvider",
    "SearchConsoleAdapter",
    "SearchVolumeProvider",
    "SearchVolumeQuote",
    "WordPressRestAdapter",
    "parse_rankmath_head_html",
]
