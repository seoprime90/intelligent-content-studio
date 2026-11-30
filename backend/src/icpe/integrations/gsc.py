"""Google Search Console REST API adapter (read-only Search Analytics)."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any
from urllib.parse import quote

import httpx
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account

from icpe.integrations.interfaces import ConnectionCheckResult, GscPerformanceRow

GSC_READONLY_SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]
GSC_API_BASE = "https://www.googleapis.com/webmasters/v3"


class GoogleSearchConsoleAdapter:
    """Fetches query/page/date metrics from Google Search Console."""

    def __init__(
        self,
        *,
        service_account_info: dict[str, Any] | None = None,
        access_token: str | None = None,
        timeout_seconds: float = 25.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._service_account_info = service_account_info
        self._static_access_token = access_token
        self._timeout = timeout_seconds
        self._external_client = client

    async def _get_bearer_token(self) -> str:
        if self._static_access_token:
            return self._static_access_token
        if not self._service_account_info:
            raise ValueError("GSC credentials are not configured")

        def _refresh() -> str:
            creds = service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call]
                self._service_account_info,
                scopes=GSC_READONLY_SCOPES,
            )
            creds.refresh(GoogleAuthRequest())
            if not creds.token:
                raise ValueError("Failed to obtain Google OAuth access token")
            return str(creds.token)

        return await asyncio.to_thread(_refresh)

    async def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._external_client is not None:
            return self._external_client, False
        return httpx.AsyncClient(timeout=self._timeout), True

    async def test_connection(self, property_uri: str) -> ConnectionCheckResult:
        try:
            token = await self._get_bearer_token()
        except Exception as exc:
            return ConnectionCheckResult(
                ok=False,
                provider="gsc",
                message=f"GSC credential error: {exc}",
                details={},
            )

        encoded = quote(property_uri, safe="")
        client, owns = await self._get_client()
        try:
            resp = await client.get(
                f"{GSC_API_BASE}/sites/{encoded}",
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code == 200:
                return ConnectionCheckResult(
                    ok=True,
                    provider="gsc",
                    message="Google Search Console property verified",
                    details={"property_uri": property_uri},
                )
            return ConnectionCheckResult(
                ok=False,
                provider="gsc",
                message=f"GSC property check failed (HTTP {resp.status_code})",
                details={"status_code": resp.status_code},
            )
        except httpx.HTTPError as exc:
            return ConnectionCheckResult(
                ok=False,
                provider="gsc",
                message=f"GSC request failed: {exc}",
                details={},
            )
        finally:
            if owns:
                await client.aclose()

    async def fetch_performance(
        self, property_uri: str, start_date: date, end_date: date
    ) -> list[GscPerformanceRow]:
        token = await self._get_bearer_token()
        encoded = quote(property_uri, safe="")
        url = f"{GSC_API_BASE}/sites/{encoded}/searchAnalytics/query"

        client, owns = await self._get_client()
        rows_out: list[GscPerformanceRow] = []
        start_row = 0
        row_limit = 25000

        try:
            while True:
                payload = {
                    "startDate": start_date.isoformat(),
                    "endDate": end_date.isoformat(),
                    "dimensions": ["query", "page", "date"],
                    "rowLimit": row_limit,
                    "startRow": start_row,
                }
                resp = await client.post(
                    url,
                    json=payload,
                    headers={"Authorization": f"Bearer {token}"},
                )
                resp.raise_for_status()
                body = resp.json()
                raw_rows = body.get("rows") or []
                if not raw_rows:
                    break

                for r in raw_rows:
                    keys = r.get("keys") or []
                    if len(keys) < 3:
                        continue
                    query_str, page_url, date_str = str(keys[0]), str(keys[1]), str(keys[2])
                    ctr_fraction = float(r.get("ctr", 0.0))
                    rows_out.append(
                        GscPerformanceRow(
                            query=query_str,
                            page_url=page_url,
                            metric_date=date.fromisoformat(date_str),
                            clicks=int(r.get("clicks", 0)),
                            impressions=int(r.get("impressions", 0)),
                            ctr_percent=round(ctr_fraction * 100.0, 2),
                            position=round(float(r.get("position", 0.0)), 2),
                        )
                    )

                if len(raw_rows) < row_limit:
                    break
                start_row += row_limit
        finally:
            if owns:
                await client.aclose()

        return rows_out
