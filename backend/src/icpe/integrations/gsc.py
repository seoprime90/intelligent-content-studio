"""Google Search Console REST API adapter (read-only Search Analytics)."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account

from icpe.integrations.interfaces import ConnectionCheckResult, GscPerformanceRow

GSC_READONLY_SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]
GSC_API_BASE = "https://www.googleapis.com/webmasters/v3"


class GscCredentialFormatError(ValueError):
    """Raised when Google Service Account JSON or PEM private_key is malformed."""


class GscOAuthError(ValueError):
    """Raised when Google OAuth token refresh fails with the supplied key."""


def normalize_and_validate_service_account_info(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate required Service Account fields, normalize PEM newlines, and verify key ASN.1."""
    if not isinstance(raw, dict):
        raise GscCredentialFormatError("Service Account JSON must be a JSON object")

    if raw.get("type") != "service_account":
        raise GscCredentialFormatError("Service Account JSON must have type='service_account'")

    client_email = str(raw.get("client_email") or "").strip()
    if not client_email or "@" not in client_email:
        raise GscCredentialFormatError("Service Account JSON is missing a valid client_email")

    raw_pk = raw.get("private_key")
    if not isinstance(raw_pk, str) or not raw_pk.strip():
        raise GscCredentialFormatError("Service Account JSON is missing private_key")

    # Normalize common double-escaped or CRLF PEM newlines without mutating other fields
    normalized_pk = (
        raw_pk.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\r\n", "\n").strip()
    )
    if not normalized_pk.endswith("\n"):
        normalized_pk = f"{normalized_pk}\n"

    if "-----BEGIN " not in normalized_pk or "-----END " not in normalized_pk:
        raise GscCredentialFormatError(
            "Service Account private_key must be a valid PEM private key"
        )

    try:
        load_pem_private_key(normalized_pk.encode("utf-8"), password=None)
    except Exception as exc:
        raise GscCredentialFormatError(
            f"Invalid Service Account PEM private_key: {type(exc).__name__}"
        ) from exc

    normalized = dict(raw)
    normalized["client_email"] = client_email
    normalized["private_key"] = normalized_pk
    if not normalized.get("token_uri"):
        normalized["token_uri"] = "https://oauth2.googleapis.com/token"
    return normalized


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
            raise GscCredentialFormatError("GSC credentials are not configured")

        normalized_info = normalize_and_validate_service_account_info(self._service_account_info)

        def _refresh() -> str:
            try:
                creds = service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call]
                    normalized_info,
                    scopes=GSC_READONLY_SCOPES,
                )
            except Exception as exc:
                raise GscCredentialFormatError(
                    f"Invalid Service Account payload: {type(exc).__name__}"
                ) from exc
            try:
                creds.refresh(GoogleAuthRequest())
            except Exception as exc:
                raise GscOAuthError(
                    f"Failed to exchange Google OAuth token: {type(exc).__name__}"
                ) from exc
            if not creds.token:
                raise GscOAuthError("Failed to obtain Google OAuth access token")
            return str(creds.token)

        return await asyncio.to_thread(_refresh)

    async def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._external_client is not None:
            return self._external_client, False
        return httpx.AsyncClient(timeout=self._timeout), True

    async def test_connection(self, property_uri: str) -> ConnectionCheckResult:
        try:
            token = await self._get_bearer_token()
        except GscCredentialFormatError as exc:
            return ConnectionCheckResult(
                ok=False,
                provider="gsc",
                message=f"GSC credential format error: {exc}",
                details={"error_kind": "credential_format"},
            )
        except GscOAuthError as exc:
            return ConnectionCheckResult(
                ok=False,
                provider="gsc",
                message=f"GSC OAuth error: {exc}",
                details={"error_kind": "oauth_error"},
            )
        except Exception as exc:
            return ConnectionCheckResult(
                ok=False,
                provider="gsc",
                message=f"GSC credential error: {type(exc).__name__}",
                details={"error_kind": "credential_error"},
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
            if resp.status_code == 403:
                return ConnectionCheckResult(
                    ok=False,
                    provider="gsc",
                    message=(
                        "GSC permission denied (HTTP 403): grant the Service Account access "
                        "to this property in Google Search Console"
                    ),
                    details={"status_code": 403, "error_kind": "permission_denied"},
                )
            if resp.status_code == 404:
                return ConnectionCheckResult(
                    ok=False,
                    provider="gsc",
                    message=(
                        "GSC property not found (HTTP 404): verify the Property URI "
                        "(e.g. sc-domain:example.com or https://example.com/)"
                    ),
                    details={"status_code": 404, "error_kind": "property_not_found"},
                )
            return ConnectionCheckResult(
                ok=False,
                provider="gsc",
                message=f"GSC property check failed (HTTP {resp.status_code})",
                details={"status_code": resp.status_code, "error_kind": "api_error"},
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
