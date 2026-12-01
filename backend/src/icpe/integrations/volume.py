"""Extensible Search Volume Provider boundary.

GSC does not provide search volume. This module defines the clean fallback
and future adapter contract for Ahrefs / Semrush / DataForSEO.
"""

from __future__ import annotations

from icpe.integrations.interfaces import SearchVolumeQuote


class NullSearchVolumeProvider:
    """Default provider when no external keyword-volume API is connected."""

    provider_name = "none"

    async def fetch_volumes(
        self, keywords: list[str], locale: str = "fa-IR"
    ) -> dict[str, SearchVolumeQuote]:
        return {}
