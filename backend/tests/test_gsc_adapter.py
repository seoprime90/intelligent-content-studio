"""Google Search Console adapter and integration lifecycle tests."""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import AsyncClient

from icpe.integrations.gsc import (
    GoogleSearchConsoleAdapter,
    GscApiError,
    GscCredentialFormatError,
    normalize_and_validate_service_account_info,
)


def _make_synthetic_service_account(*, escape_newlines: bool = False) -> dict[str, Any]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    if escape_newlines:
        pem = pem.replace("\n", "\\n")
    return {
        "type": "service_account",
        "project_id": "icpe-test-project",
        "private_key_id": "test-key-id-001",
        "private_key": pem,
        "client_email": "icpe-gsc@icpe-test-project.iam.gserviceaccount.com",
        "client_id": "1234567890",
        "token_uri": "https://oauth2.googleapis.com/token",
    }


@pytest.mark.asyncio
async def test_gsc_adapter_fetches_and_normalizes_metrics() -> None:
    prop = "https://shop.example/"
    with respx.mock() as mock:
        mock.get(
            "https://www.googleapis.com/webmasters/v3/sites/https%3A%2F%2Fshop.example%2F"
        ).mock(
            return_value=httpx.Response(200, json={"siteUrl": prop, "permissionLevel": "siteOwner"})
        )
        mock.post(
            "https://www.googleapis.com/webmasters/v3/sites/https%3A%2F%2Fshop.example%2F/searchAnalytics/query"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "rows": [
                        {
                            "keys": [
                                "خرید کفش کوهنوردی",
                                "https://shop.example/hiking-shoes/",
                                "2026-11-15",
                            ],
                            "clicks": 42,
                            "impressions": 1200,
                            "ctr": 0.035,
                            "position": 6.4,
                        }
                    ]
                },
            )
        )

        adapter = GoogleSearchConsoleAdapter(access_token="fake-test-token")
        check = await adapter.test_connection(prop)
        assert check.ok is True

        rows = await adapter.fetch_performance(prop, date(2026, 11, 1), date(2026, 11, 15))
        assert len(rows) == 1
        assert rows[0].query == "خرید کفش کوهنوردی"
        assert rows[0].clicks == 42
        assert rows[0].impressions == 1200
        assert rows[0].ctr_percent == 3.5
        assert rows[0].position == 6.4


def test_gsc_service_account_normalization_and_validation() -> None:
    valid_sa = _make_synthetic_service_account(escape_newlines=False)
    norm_valid = normalize_and_validate_service_account_info(valid_sa)
    assert norm_valid["private_key"].startswith("-----BEGIN PRIVATE KEY-----\n")

    escaped_sa = _make_synthetic_service_account(escape_newlines=True)
    assert "\\n" in escaped_sa["private_key"]
    norm_escaped = normalize_and_validate_service_account_info(escaped_sa)
    assert "\\n" not in norm_escaped["private_key"]
    assert norm_escaped["private_key"].startswith("-----BEGIN PRIVATE KEY-----\n")

    truncated_sa = dict(valid_sa)
    truncated_sa["private_key"] = (
        "-----BEGIN PRIVATE KEY-----\nMIIBVQIBADANBgkqhkiG\n-----END PRIVATE KEY-----\n"
    )
    with pytest.raises(GscCredentialFormatError):
        normalize_and_validate_service_account_info(truncated_sa)

    missing_email_sa = dict(valid_sa)
    missing_email_sa.pop("client_email", None)
    with pytest.raises(GscCredentialFormatError):
        normalize_and_validate_service_account_info(missing_email_sa)


@pytest.mark.asyncio
async def test_gsc_adapter_distinguishes_permission_denied_and_not_found() -> None:
    prop = "sc-domain:shop.example"
    with respx.mock() as mock:
        mock.get("https://www.googleapis.com/webmasters/v3/sites/sc-domain%3Ashop.example").mock(
            side_effect=[
                httpx.Response(403, json={"error": {"message": "Forbidden"}}),
                httpx.Response(404, json={"error": {"message": "Not Found"}}),
            ]
        )
        adapter = GoogleSearchConsoleAdapter(access_token="fake-test-token")
        r403 = await adapter.test_connection(prop)
        assert r403.ok is False
        assert r403.details["error_kind"] == "permission_denied"
        assert "permission denied" in r403.message.lower()

        r404 = await adapter.test_connection(prop)
        assert r404.ok is False
        assert r404.details["error_kind"] == "property_not_found"
        assert "not found" in r404.message.lower()


@pytest.mark.asyncio
async def test_gsc_configure_preserves_valid_credentials_and_isolates_tenants(
    api_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers_a = {"X-Tenant-Id": "tenant-gsc-life-a"}
    headers_b = {"X-Tenant-Id": "tenant-gsc-life-b"}

    site = (
        await api_client.post(
            "/api/v1/sites",
            json={
                "name": "GSC Shop",
                "domain": "gsc-shop.example",
                "base_url": "https://gsc-shop.example",
            },
            headers=headers_a,
        )
    ).json()
    site_id = site["site_id"]

    sa = _make_synthetic_service_account(escape_newlines=True)

    async def _fake_bearer(self: GoogleSearchConsoleAdapter) -> str:
        assert self._service_account_info is not None
        normalize_and_validate_service_account_info(self._service_account_info)
        return "synthetic-oauth-token"

    monkeypatch.setattr(GoogleSearchConsoleAdapter, "_get_bearer_token", _fake_bearer)

    with respx.mock(assert_all_called=False) as mock:
        mock.get(
            "https://www.googleapis.com/webmasters/v3/sites/sc-domain%3Agsc-shop.example"
        ).mock(return_value=httpx.Response(200, json={"siteUrl": "sc-domain:gsc-shop.example"}))

        res_ok = await api_client.put(
            f"/api/v1/sites/{site_id}/integrations/gsc",
            json={"property_uri": "sc-domain:gsc-shop.example", "service_account_json": sa},
            headers=headers_a,
        )
        assert res_ok.status_code == 200
        assert res_ok.json()["status"] == "connected"
        assert res_ok.json()["has_credentials"] is True
        assert "PRIVATE KEY" not in res_ok.text
        assert sa["client_email"] not in res_ok.text

        # Update without supplying service_account_json -> preserves existing valid credentials
        res_omit = await api_client.put(
            f"/api/v1/sites/{site_id}/integrations/gsc",
            json={"property_uri": "sc-domain:gsc-shop.example", "default_days": 30},
            headers=headers_a,
        )
        assert res_omit.status_code == 200
        assert res_omit.json()["status"] == "connected"
        assert res_omit.json()["has_credentials"] is True

        # Update with malformed/truncated credentials -> 422 and preserves previous valid creds
        bad_sa = dict(sa)
        bad_sa["private_key"] = "not-a-valid-pem"
        res_bad = await api_client.put(
            f"/api/v1/sites/{site_id}/integrations/gsc",
            json={"property_uri": "sc-domain:gsc-shop.example", "service_account_json": bad_sa},
            headers=headers_a,
        )
        assert res_bad.status_code == 422

        # Confirm previous valid credentials still work when omitted
        res_after = await api_client.put(
            f"/api/v1/sites/{site_id}/integrations/gsc",
            json={"property_uri": "sc-domain:gsc-shop.example"},
            headers=headers_a,
        )
        assert res_after.status_code == 200
        assert res_after.json()["status"] == "connected"

    # Cross-tenant access denied (404)
    cross = await api_client.put(
        f"/api/v1/sites/{site_id}/integrations/gsc",
        json={"property_uri": "sc-domain:gsc-shop.example"},
        headers=headers_b,
    )
    assert cross.status_code == 404


@pytest.mark.asyncio
async def test_wordpress_configure_and_discovery_syncs_rankmath_indicator(
    api_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from icpe.integrations.interfaces import ConnectionCheckResult
    from icpe.integrations.wordpress import WordPressDiscoveredCapabilities, WordPressRestAdapter

    headers = {"X-Tenant-Id": "tenant-rm-sync"}
    site = (
        await api_client.post(
            "/api/v1/sites",
            json={
                "name": "RM Shop",
                "domain": "rm-shop.example",
                "base_url": "https://rm-shop.example",
            },
            headers=headers,
        )
    ).json()
    site_id = site["site_id"]

    async def _wp_ok(self: WordPressRestAdapter) -> ConnectionCheckResult:
        return ConnectionCheckResult(ok=True, provider="wordpress", message="Connected", details={})

    async def _disc_rm_yes(self: WordPressRestAdapter) -> WordPressDiscoveredCapabilities:
        return WordPressDiscoveredCapabilities(
            rest_api_available=True,
            rankmath_detected=True,
            rankmath_advertised_mode="rest_meta",
            post_types=[{"slug": "post"}, {"slug": "page"}],
        )

    async def _disc_rm_no(self: WordPressRestAdapter) -> WordPressDiscoveredCapabilities:
        return WordPressDiscoveredCapabilities(
            rest_api_available=True,
            rankmath_detected=False,
            rankmath_advertised_mode="none",
            post_types=[{"slug": "post"}, {"slug": "page"}],
        )

    monkeypatch.setattr(WordPressRestAdapter, "test_connection", _wp_ok)
    monkeypatch.setattr(WordPressRestAdapter, "discover_capabilities", _disc_rm_yes)

    res1 = await api_client.put(
        f"/api/v1/sites/{site_id}/integrations/wordpress",
        json={
            "base_url": "https://rm-shop.example",
            "username": "wpuser",
            "app_password": "app-pw",
        },
        headers=headers,
    )
    assert res1.status_code == 200
    assert res1.json()["status"] == "connected"

    site1 = (await api_client.get(f"/api/v1/sites/{site_id}", headers=headers)).json()
    rm1 = next(i for i in site1["integrations"] if i["provider"] == "rankmath")
    assert rm1["status"] == "connected"

    # When Rank Math is NOT detected -> rankmath status is "unavailable"
    monkeypatch.setattr(WordPressRestAdapter, "discover_capabilities", _disc_rm_no)
    res2 = await api_client.put(
        f"/api/v1/sites/{site_id}/integrations/wordpress",
        json={"base_url": "https://rm-shop.example", "username": "wpuser"},
        headers=headers,
    )
    assert res2.status_code == 200
    site2 = (await api_client.get(f"/api/v1/sites/{site_id}", headers=headers)).json()
    rm2 = next(i for i in site2["integrations"] if i["provider"] == "rankmath")
    assert rm2["status"] == "unavailable"


@pytest.mark.asyncio
async def test_gsc_fetch_performance_retries_transient_errors_and_recovers() -> None:
    prop = "sc-domain:shop.example"
    url = "https://www.googleapis.com/webmasters/v3/sites/sc-domain%3Ashop.example/searchAnalytics/query"
    with respx.mock() as mock:
        route = mock.post(url).mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "rate limit"}),
                httpx.Response(503, json={"error": "unavailable"}),
                httpx.Response(
                    200,
                    json={
                        "rows": [
                            {
                                "keys": ["تست ریترای", "https://shop.example/", "2026-12-10"],
                                "clicks": 7,
                                "impressions": 70,
                                "ctr": 0.1,
                                "position": 3.0,
                            }
                        ]
                    },
                ),
            ]
        )
        adapter = GoogleSearchConsoleAdapter(
            access_token="secret-test-bearer-token",
            max_retries=2,
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
        )
        rows = await adapter.fetch_performance(prop, date(2026, 12, 1), date(2026, 12, 10))
        assert len(rows) == 1
        assert route.call_count == 3


@pytest.mark.asyncio
async def test_gsc_fetch_performance_exhausts_retries_and_does_not_retry_permanent_errors() -> (
    None
):
    prop = "sc-domain:shop.example"
    url = "https://www.googleapis.com/webmasters/v3/sites/sc-domain%3Ashop.example/searchAnalytics/query"
    secret = "super-secret-oauth-token"

    with respx.mock() as mock:
        route_502 = mock.post(url).mock(return_value=httpx.Response(502, text="bad gateway"))
        adapter = GoogleSearchConsoleAdapter(
            access_token=secret,
            max_retries=2,
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
        )
        with pytest.raises(GscApiError) as exc_info:
            await adapter.fetch_performance(prop, date(2026, 12, 1), date(2026, 12, 10))
        assert exc_info.value.status_code == 502
        assert exc_info.value.error_kind == "transient_server_error"
        assert route_502.call_count == 3
        assert secret not in str(exc_info.value)

    for status_code, expected_kind in ((403, "permission_denied"), (404, "property_not_found")):
        with respx.mock() as mock:
            route = mock.post(url).mock(return_value=httpx.Response(status_code, text="denied"))
            adapter = GoogleSearchConsoleAdapter(
                access_token=secret,
                max_retries=3,
                backoff_base_seconds=0.0,
                backoff_max_seconds=0.0,
            )
            with pytest.raises(GscApiError) as exc_info:
                await adapter.fetch_performance(prop, date(2026, 12, 1), date(2026, 12, 10))
            assert exc_info.value.status_code == status_code
            assert exc_info.value.error_kind == expected_kind
            assert route.call_count == 1  # No retry on permanent error
            assert secret not in str(exc_info.value)


@pytest.mark.asyncio
async def test_gsc_oauth_error_sanitizes_exception_and_preserves_credentials(
    api_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from google.oauth2 import service_account

    headers = {"X-Tenant-Id": "tenant-gsc-oauth-err"}
    site = (
        await api_client.post(
            "/api/v1/sites",
            json={
                "name": "OAuth Err Shop",
                "domain": "oauth-err.example",
                "base_url": "https://oauth-err.example",
            },
            headers=headers,
        )
    ).json()
    site_id = site["site_id"]
    sa = _make_synthetic_service_account(escape_newlines=False)

    # First configure a valid connected credential
    async def _fake_bearer_ok(self: GoogleSearchConsoleAdapter) -> str:
        return "synthetic-oauth-token"

    monkeypatch.setattr(GoogleSearchConsoleAdapter, "_get_bearer_token", _fake_bearer_ok)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(
            "https://www.googleapis.com/webmasters/v3/sites/sc-domain%3Aoauth-err.example"
        ).mock(return_value=httpx.Response(200, json={"siteUrl": "sc-domain:oauth-err.example"}))
        res_ok = await api_client.put(
            f"/api/v1/sites/{site_id}/integrations/gsc",
            json={"property_uri": "sc-domain:oauth-err.example", "service_account_json": sa},
            headers=headers,
        )
        assert res_ok.status_code == 200
        assert res_ok.json()["status"] == "connected"

    # Now restore real _get_bearer_token and fail creds.refresh with a sensitive message
    monkeypatch.undo()

    class _FakeCreds:
        token: str | None = None

        def refresh(self, _request: Any) -> None:
            raise RuntimeError("sensitive-internal-secret-token-xyz")

    def _fake_from_sa(info: dict[str, Any], scopes: list[str]) -> _FakeCreds:
        return _FakeCreds()

    monkeypatch.setattr(service_account.Credentials, "from_service_account_info", _fake_from_sa)

    res_fail = await api_client.put(
        f"/api/v1/sites/{site_id}/integrations/gsc",
        json={"property_uri": "sc-domain:oauth-err.example", "service_account_json": sa},
        headers=headers,
    )
    assert res_fail.status_code == 422
    assert "RuntimeError" in res_fail.json()["detail"]
    assert "sensitive-internal-secret-token-xyz" not in res_fail.text

    # Confirm the previously valid credential remains connected
    site_after = (await api_client.get(f"/api/v1/sites/{site_id}", headers=headers)).json()
    gsc_after = next(i for i in site_after["integrations"] if i["provider"] == "gsc")
    assert gsc_after["status"] == "connected"
    assert gsc_after["has_credentials"] is True
