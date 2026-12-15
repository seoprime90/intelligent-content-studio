"""End-to-end FastAPI API tests including secret redaction and full workflow."""

from __future__ import annotations

import httpx
import pytest
import respx
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_end_to_end_site_config_secret_redaction_and_sync(api_client: AsyncClient) -> None:
    headers = {"X-Tenant-Id": "tenant-e2e"}
    # 1. Create site
    res = await api_client.post(
        "/api/v1/sites",
        json={"name": "E2E Shop", "domain": "e2e-wp.example"},
        headers=headers,
    )
    assert res.status_code == 201
    site_id = res.json()["site_id"]

    # 2. Configure WordPress integration (mock WP site) & verify password is NEVER returned
    base = "https://e2e-wp.example"
    with respx.mock(assert_all_called=False) as mock:
        # WordPress capability discovery runs during integration setup.
        mock.get(f"{base}/wp-json/").mock(
            return_value=httpx.Response(200, json={"namespaces": ["wp/v2"], "routes": {}})
        )
        mock.get(f"{base}/wp-json/wp/v2/types?context=edit").mock(
            return_value=httpx.Response(
                200,
                json={
                    "post": {
                        "name": "Posts",
                        "rest_base": "posts",
                        "supports": {"editor": True},
                    }
                },
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/categories?per_page=100").mock(
            return_value=httpx.Response(200, json=[])
        )
        mock.get(f"{base}/wp-json/wp/v2/tags?per_page=100").mock(
            return_value=httpx.Response(200, json=[])
        )
        mock.get(f"{base}/wp-json/wp/v2/users/me?context=edit").mock(
            return_value=httpx.Response(200, json={"capabilities": {"upload_files": True}})
        )
        mock.options(f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                200,
                json={
                    "schema": {
                        "properties": {
                            "meta": {"properties": {"rank_math_focus_keyword": {}}}
                        }
                    }
                },
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/users/me").mock(
            return_value=httpx.Response(200, json={"name": "editor"})
        )
        wp_cfg = await api_client.put(
            f"/api/v1/sites/{site_id}/integrations/wordpress",
            json={"username": "editor", "app_password": "SECRET-APP-PASSWORD-123"},
            headers=headers,
        )
        assert wp_cfg.status_code == 200
        cfg_body = wp_cfg.json()
        assert cfg_body["status"] == "connected"
        assert cfg_body["has_credentials"] is True
        assert "SECRET-APP-PASSWORD-123" not in wp_cfg.text

        # Trigger WP sync via API
        mock.get(f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                200,
                headers={"X-WP-TotalPages": "1"},
                json=[
                    {
                        "id": 1,
                        "type": "post",
                        "status": "publish",
                        "link": f"{base}/jacket/",
                        "slug": "jacket",
                        "title": {"rendered": "راهنمای خرید کاپشن کوهنوردی"},
                        "excerpt": {"rendered": "<p>کاپشن ضدآب</p>"},
                        "meta": {"rank_math_focus_keyword": "کاپشن کوهنوردی"},
                    }
                ],
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/pages").mock(
            return_value=httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[])
        )
        mock.get(f"{base}/wp-json/rankmath/v1/getHead").mock(
            return_value=httpx.Response(404, json={"code": "rest_no_route"})
        )
        sync_resp = await api_client.post(
            f"/api/v1/sites/{site_id}/sync",
            json={"job_type": "wordpress_inventory"},
            headers=headers,
        )
        assert sync_resp.status_code == 201
        assert sync_resp.json()["status"] == "completed"
        assert sync_resp.json()["items_discovered"] == 1

    # 3. Verify inventory, keywords, intent, clusters, analysis, and dashboard APIs
    inv = await api_client.get(f"/api/v1/sites/{site_id}/inventory", headers=headers)
    assert inv.status_code == 200
    assert inv.json()["total"] == 1
    assert inv.json()["items"][0]["focus_keyword"] == "کاپشن کوهنوردی"

    kws = await api_client.get(f"/api/v1/sites/{site_id}/keywords", headers=headers)
    assert kws.status_code == 200
    assert kws.json()["total"] == 1
    assert kws.json()["items"][0]["search_volume"] is None

    cls_res = await api_client.post(f"/api/v1/sites/{site_id}/intent/classify", headers=headers)
    assert cls_res.status_code == 200
    assert cls_res.json()["classified"] == 2

    auto_cl = await api_client.post(f"/api/v1/sites/{site_id}/clusters/auto", headers=headers)
    assert auto_cl.status_code == 200
    assert len(auto_cl.json()["clusters"]) >= 1

    an_res = await api_client.post(f"/api/v1/sites/{site_id}/intelligence/analyze", headers=headers)
    assert an_res.status_code == 200

    dash = await api_client.get(f"/api/v1/sites/{site_id}/intelligence/dashboard", headers=headers)
    assert dash.status_code == 200
    assert dash.json()["kpis"]["indexed_pages"] == 1
    assert dash.json()["kpis"]["keywords"] == 1
