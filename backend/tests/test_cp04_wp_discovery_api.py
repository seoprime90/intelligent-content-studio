"""CP04-PR1 WordPress read-only discovery, SSRF, RBAC, and API integration tests."""

from __future__ import annotations

import httpx
import pytest
import respx
from fastapi import Header
from httpx import AsyncClient

from icpe.integrations.wordpress import WordPressRestAdapter
from icpe.security.auth import (
    TenantContext,
    get_authoritative_tenant_context,
    get_tenant_context,
)


@pytest.mark.asyncio
async def test_wordpress_discover_capabilities_rest_meta_and_readonly() -> None:
    base = "https://wp-discover.example"
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{base}/wp-json/").mock(
            return_value=httpx.Response(
                200,
                headers={"X-WP-Version": "6.7.1"},
                json={"namespaces": ["wp/v2", "rankmath/v1"], "routes": {}},
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/types").mock(
            return_value=httpx.Response(
                200,
                json={
                    "post": {
                        "name": "Posts",
                        "rest_base": "posts",
                        "supports": {"title": True, "editor": True},
                    }
                },
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/categories").mock(
            return_value=httpx.Response(
                200, json=[{"id": 1, "name": "Tech", "slug": "tech", "count": 5}]
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/tags").mock(
            return_value=httpx.Response(
                200, json=[{"id": 2, "name": "SEO", "slug": "seo", "count": 3}]
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/users/me").mock(
            return_value=httpx.Response(200, json={"id": 1, "capabilities": {"upload_files": True}})
        )
        mock.request("OPTIONS", f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                200,
                json={
                    "schema": {
                        "properties": {
                            "meta": {
                                "properties": {
                                    "rank_math_title": {"type": "string"},
                                    "rank_math_description": {"type": "string"},
                                    "_icpe_idempotency_key": {"type": "string"},
                                }
                            }
                        }
                    }
                },
            )
        )

        adapter = WordPressRestAdapter(
            base_url=base, username="icpe-bot", app_password="app-password"
        )
        caps = await adapter.discover_capabilities()

        assert caps.wp_version == "6.7.1"
        assert caps.rest_api_available is True
        assert caps.gutenberg_supported is True
        assert caps.media_upload_supported is True
        assert caps.rankmath_detected is True
        assert caps.rankmath_advertised_mode == "rest_meta"
        assert caps.rankmath_write_verified is False
        assert caps.icpe_correlation_meta_advertised is True
        assert caps.icpe_correlation_meta_verified is False
        assert len(caps.post_types) == 1
        assert caps.post_types[0]["editor_supported"] is True
        assert caps.categories[0]["slug"] == "tech"
        assert caps.tags[0]["slug"] == "seo"
        assert all(call.request.method in ("GET", "OPTIONS") for call in mock.calls)


@pytest.mark.asyncio
async def test_wordpress_discover_capabilities_per_post_type_editor_via_edit_context() -> None:
    base = "https://wp-gutenberg.example"
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{base}/wp-json/").mock(
            return_value=httpx.Response(200, json={"namespaces": ["wp/v2"], "routes": {}})
        )
        edit_types_route = mock.get(f"{base}/wp-json/wp/v2/types", params={"context": "edit"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "post": {
                        "name": "Posts",
                        "rest_base": "posts",
                        "supports": {"title": True, "editor": [{"notes": True}]},
                    },
                    "page": {
                        "name": "Pages",
                        "rest_base": "pages",
                        "supports": {"title": True, "editor": True},
                    },
                    "attachment": {
                        "name": "Media",
                        "rest_base": "media",
                        "supports": {"title": True, "author": True},
                    },
                },
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/categories").mock(return_value=httpx.Response(200, json=[]))
        mock.get(f"{base}/wp-json/wp/v2/tags").mock(return_value=httpx.Response(200, json=[]))
        mock.request("OPTIONS", f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, json={})
        )
        mock.get(f"{base}/wp-json/wp/v2/users/me").mock(
            return_value=httpx.Response(200, json={"id": 1, "capabilities": {"upload_files": True}})
        )
        mock.request("OPTIONS", f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, json={})
        )
        mock.get(f"{base}/wp-json/wp/v2/posts").mock(return_value=httpx.Response(200, json=[]))

        adapter = WordPressRestAdapter(
            base_url=base, username="icpe-bot", app_password="app-password"
        )
        caps = await adapter.discover_capabilities()

        assert edit_types_route.called
        assert caps.gutenberg_supported is True
        by_slug = {pt["slug"]: pt for pt in caps.post_types}
        assert by_slug["post"]["editor_supported"] is True
        assert by_slug["page"]["editor_supported"] is True
        assert by_slug["attachment"]["editor_supported"] is False
        assert caps.media_upload_supported is True


@pytest.mark.asyncio
async def test_wordpress_discover_capabilities_missing_supports_in_view_context_is_unknown() -> (
    None
):
    base = "https://wp-view-only.example"
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{base}/wp-json/").mock(
            return_value=httpx.Response(200, json={"namespaces": ["wp/v2"], "routes": {}})
        )
        mock.get(f"{base}/wp-json/wp/v2/types").mock(
            return_value=httpx.Response(
                200,
                json={
                    "post": {"name": "Posts", "rest_base": "posts"},
                    "page": {"name": "Pages", "rest_base": "pages"},
                },
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/categories").mock(return_value=httpx.Response(200, json=[]))
        mock.get(f"{base}/wp-json/wp/v2/tags").mock(return_value=httpx.Response(200, json=[]))
        mock.request("OPTIONS", f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, json={})
        )

        adapter = WordPressRestAdapter(base_url=base)
        caps = await adapter.discover_capabilities()

        assert caps.rest_api_available is True
        assert caps.gutenberg_supported is False
        assert all(pt["editor_supported"] is None for pt in caps.post_types)


@pytest.mark.asyncio
@pytest.mark.parametrize("edit_status", [401, 403])
async def test_wordpress_discover_capabilities_edit_context_forbidden_falls_back_safely(
    edit_status: int,
) -> None:
    base = "https://wp-edit-denied.example"
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{base}/wp-json/").mock(
            return_value=httpx.Response(
                200, json={"namespaces": ["wp/v2", "rankmath/v1"], "routes": {}}
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/types", params={"context": "edit"}).mock(
            return_value=httpx.Response(edit_status, json={"code": "rest_forbidden"})
        )
        mock.get(f"{base}/wp-json/wp/v2/types").mock(
            return_value=httpx.Response(
                200,
                json={"post": {"name": "Posts", "rest_base": "posts"}},
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/categories").mock(return_value=httpx.Response(200, json=[]))
        mock.get(f"{base}/wp-json/wp/v2/tags").mock(return_value=httpx.Response(200, json=[]))
        mock.request("OPTIONS", f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, json={})
        )
        mock.get(f"{base}/wp-json/wp/v2/users/me").mock(
            return_value=httpx.Response(200, json={"id": 1, "capabilities": {"upload_files": True}})
        )
        mock.request("OPTIONS", f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, json={})
        )
        mock.get(f"{base}/wp-json/wp/v2/posts").mock(return_value=httpx.Response(200, json=[]))

        adapter = WordPressRestAdapter(
            base_url=base, username="icpe-bot", app_password="app-password"
        )
        caps = await adapter.discover_capabilities()

        assert caps.rest_api_available is True
        assert caps.gutenberg_supported is False
        assert caps.post_types[0]["slug"] == "post"
        assert caps.post_types[0]["editor_supported"] is None
        assert caps.media_upload_supported is True
        assert caps.rankmath_detected is True
        assert caps.rankmath_advertised_mode == "rankmath_api"


@pytest.mark.asyncio
async def test_wordpress_discover_capabilities_aggregate_gutenberg_ignores_auxiliary_types() -> (
    None
):
    base = "https://wp-aux-only.example"
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{base}/wp-json/").mock(
            return_value=httpx.Response(200, json={"namespaces": ["wp/v2"], "routes": {}})
        )
        mock.get(f"{base}/wp-json/wp/v2/types", params={"context": "edit"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "post": {
                        "name": "Posts",
                        "rest_base": "posts",
                        "supports": {"title": True, "editor": False},
                    },
                    "page": {
                        "name": "Pages",
                        "rest_base": "pages",
                        "supports": {"title": True, "editor": True},
                    },
                    "wp_block": {
                        "name": "Patterns",
                        "rest_base": "blocks",
                        "supports": {"title": True, "editor": True},
                    },
                },
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/categories").mock(return_value=httpx.Response(200, json=[]))
        mock.get(f"{base}/wp-json/wp/v2/tags").mock(return_value=httpx.Response(200, json=[]))
        mock.get(f"{base}/wp-json/wp/v2/users/me").mock(
            return_value=httpx.Response(200, json={"id": 1, "capabilities": {"upload_files": True}})
        )
        mock.request("OPTIONS", f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, json={})
        )
        mock.get(f"{base}/wp-json/wp/v2/posts").mock(return_value=httpx.Response(200, json=[]))

        adapter = WordPressRestAdapter(
            base_url=base, username="icpe-bot", app_password="app-password"
        )
        caps = await adapter.discover_capabilities()

        by_slug = {pt["slug"]: pt for pt in caps.post_types}
        assert by_slug["post"]["editor_supported"] is False
        assert by_slug["page"]["editor_supported"] is True
        assert by_slug["wp_block"]["editor_supported"] is True
        assert caps.gutenberg_supported is False


@pytest.mark.asyncio
async def test_wordpress_discover_capabilities_gutenberg_falls_back_to_page() -> None:
    base = "https://wp-page-only.example"
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{base}/wp-json/").mock(
            return_value=httpx.Response(200, json={"namespaces": ["wp/v2"], "routes": {}})
        )
        mock.get(f"{base}/wp-json/wp/v2/types", params={"context": "edit"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "page": {
                        "name": "Pages",
                        "rest_base": "pages",
                        "supports": {"title": True, "editor": True},
                    }
                },
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/categories").mock(return_value=httpx.Response(200, json=[]))
        mock.get(f"{base}/wp-json/wp/v2/tags").mock(return_value=httpx.Response(200, json=[]))
        mock.get(f"{base}/wp-json/wp/v2/users/me").mock(
            return_value=httpx.Response(
                200, json={"id": 1, "capabilities": {"upload_files": False}}
            )
        )
        mock.request("OPTIONS", f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, json={})
        )
        mock.get(f"{base}/wp-json/wp/v2/posts").mock(return_value=httpx.Response(200, json=[]))

        adapter = WordPressRestAdapter(
            base_url=base, username="icpe-bot", app_password="app-password"
        )
        caps = await adapter.discover_capabilities()

        assert caps.gutenberg_supported is True
        assert caps.post_types[0]["slug"] == "page"
        assert caps.post_types[0]["editor_supported"] is True


@pytest.mark.asyncio
async def test_wordpress_cp04_pr1_api_endpoints_rbac_ssrf_and_isolation(
    api_client: AsyncClient,
) -> None:
    headers_a_owner = {"X-Tenant-Id": "tenant-a", "X-Actor": "owner-a", "X-Role": "owner"}
    headers_a_editor = {"X-Tenant-Id": "tenant-a", "X-Actor": "editor-a", "X-Role": "editor"}
    headers_a_viewer = {"X-Tenant-Id": "tenant-a", "X-Actor": "viewer-a", "X-Role": "viewer"}
    headers_b_owner = {"X-Tenant-Id": "tenant-b", "X-Actor": "owner-b", "X-Role": "owner"}

    # Create a public-domain site for tenant-a
    site_resp = await api_client.post(
        "/api/v1/sites",
        headers=headers_a_owner,
        json={
            "name": "WP Site",
            "domain": "wp-api.example",
            "base_url": "https://wp-api.example",
            "cms_type": "wordpress",
            "language": "fa",
        },
    )
    assert site_resp.status_code == 201
    site_id = site_resp.json()["site_id"]

    # Create a site with an SSRF target URL (127.0.0.1) to test SSRF guard
    ssrf_site_resp = await api_client.post(
        "/api/v1/sites",
        headers=headers_a_owner,
        json={
            "name": "SSRF Site",
            "domain": "ssrf.example",
            "base_url": "http://127.0.0.1",
            "cms_type": "wordpress",
            "language": "fa",
        },
    )
    assert ssrf_site_resp.status_code == 201
    ssrf_site_id = ssrf_site_resp.json()["site_id"]

    # Capabilities before discovery -> 404
    cap_before = await api_client.get(
        f"/api/v1/sites/{site_id}/wordpress/capabilities", headers=headers_a_viewer
    )
    assert cap_before.status_code == 404

    # RBAC checks: override role from X-Role header to verify require_roles() enforcement
    async def _role_ctx(
        x_tenant_id: str = Header(alias="X-Tenant-Id"),
        x_actor: str = Header(default="actor", alias="X-Actor"),
        x_role: str = Header(default="owner", alias="X-Role"),
    ) -> TenantContext:
        return TenantContext(tenant_id=x_tenant_id, actor=x_actor, role=x_role, user_id=x_actor)

    transport = api_client._transport  # type: ignore[attr-defined]
    app = transport.app
    app.dependency_overrides[get_tenant_context] = _role_ctx
    app.dependency_overrides[get_authoritative_tenant_context] = _role_ctx

    assert (
        await api_client.post(f"/api/v1/sites/{site_id}/wordpress/test", headers=headers_a_editor)
    ).status_code == 403
    assert (
        await api_client.post(
            f"/api/v1/sites/{site_id}/wordpress/discover", headers=headers_a_viewer
        )
    ).status_code == 403

    # SSRF target must be blocked on both /test and /discover
    ssrf_test = await api_client.post(
        f"/api/v1/sites/{ssrf_site_id}/wordpress/test", headers=headers_a_owner
    )
    assert ssrf_test.status_code == 200
    assert ssrf_test.json()["ok"] is False
    assert ssrf_test.json()["details"]["error_code"] == "ssrf_blocked"

    ssrf_discover = await api_client.post(
        f"/api/v1/sites/{ssrf_site_id}/wordpress/discover", headers=headers_a_editor
    )
    assert ssrf_discover.status_code == 400

    # Mock WordPress REST endpoints for valid site
    base = "https://wp-api.example"
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{base}/wp-json/wp/v2/users/me").mock(
            return_value=httpx.Response(200, json={"id": 1, "name": "wp-bot"})
        )
        mock.get(f"{base}/wp-json/").mock(
            return_value=httpx.Response(
                200, json={"namespaces": ["wp/v2", "rankmath/v1"], "routes": {}}
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/types").mock(
            return_value=httpx.Response(
                200,
                json={
                    "post": {"name": "Posts", "rest_base": "posts", "supports": {"editor": True}}
                },
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/categories").mock(return_value=httpx.Response(200, json=[]))
        mock.get(f"{base}/wp-json/wp/v2/tags").mock(return_value=httpx.Response(200, json=[]))
        mock.request("OPTIONS", f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, json={})
        )
        mock.request("OPTIONS", f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(200, json={})
        )
        mock.get(f"{base}/wp-json/wp/v2/posts").mock(return_value=httpx.Response(200, json=[]))

        # Configure encrypted integration first
        cfg_resp = await api_client.put(
            f"/api/v1/sites/{site_id}/integrations/wordpress",
            headers=headers_a_owner,
            json={
                "base_url": base,
                "username": "wp-bot",
                "app_password": "secret-app-password",
                "verify_ssl": True,
            },
        )
        assert cfg_resp.status_code == 200

        # 1. POST /wordpress/test
        test_resp = await api_client.post(
            f"/api/v1/sites/{site_id}/wordpress/test", headers=headers_a_owner
        )
        assert test_resp.status_code == 200
        assert test_resp.json()["ok"] is True
        assert "secret-app-password" not in test_resp.text

        # 2. POST /wordpress/discover
        disc_resp = await api_client.post(
            f"/api/v1/sites/{site_id}/wordpress/discover", headers=headers_a_editor
        )
        assert disc_resp.status_code == 200
        disc_data = disc_resp.json()
        assert disc_data["rest_api_available"] is True
        assert disc_data["gutenberg_supported"] is True
        assert disc_data["rankmath_detected"] is True
        assert disc_data["rankmath_advertised_mode"] == "rankmath_api"
        assert disc_data["rankmath_write_verified"] is False
        assert disc_data["icpe_correlation_meta_verified"] is False

    # 3. GET /wordpress/capabilities (viewer allowed)
    cap_after = await api_client.get(
        f"/api/v1/sites/{site_id}/wordpress/capabilities", headers=headers_a_viewer
    )
    assert cap_after.status_code == 200
    assert cap_after.json()["site_id"] == site_id

    # Cross-tenant isolation -> 404
    for method, suffix in (
        ("POST", "test"),
        ("POST", "discover"),
        ("GET", "capabilities"),
    ):
        resp = await api_client.request(
            method,
            f"/api/v1/sites/{site_id}/wordpress/{suffix}",
            headers=headers_b_owner,
        )
        assert resp.status_code == 404
