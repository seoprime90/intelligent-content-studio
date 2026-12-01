"""WordPress REST API & Rank Math adapter unit tests using HTTPX mock transport."""

from __future__ import annotations

import httpx
import pytest
import respx

from icpe.integrations.wordpress import WordPressRestAdapter


@pytest.mark.asyncio
async def test_wordpress_adapter_pagination_and_rankmath_strategies() -> None:
    base = "https://wp-test.example"
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{base}/wp-json/wp/v2/users/me").mock(
            return_value=httpx.Response(200, json={"id": 1, "name": "icpe-bot"})
        )
        # Posts page 1 (with Rank Math meta exposed)
        mock.get(f"{base}/wp-json/wp/v2/posts", params={"page": "1"}).mock(
            return_value=httpx.Response(
                200,
                headers={"X-WP-TotalPages": "1"},
                json=[
                    {
                        "id": 101,
                        "type": "post",
                        "status": "publish",
                        "link": f"{base}/hiking-shoes/",
                        "slug": "hiking-shoes",
                        "title": {"rendered": "راهنمای خرید کفش کوهنوردی"},
                        "excerpt": {"rendered": "<p>بررسی بهترین کفش‌ها</p>"},
                        "date_gmt": "2026-10-01T10:00:00",
                        "modified_gmt": "2026-11-10T12:30:00",
                        "_embedded": {"wp:term": [[{"taxonomy": "category", "name": "کوهنوردی"}]]},
                        "meta": {
                            "rank_math_focus_keyword": "کفش کوهنوردی, خرید کفش",
                            "rank_math_description": "توضیحات سئو رنک مث",
                            "rank_math_canonical_url": f"{base}/hiking-shoes/",
                            "rank_math_seo_score": 84,
                        },
                    }
                ],
            )
        )
        # Pages page 1 (without meta -> falls back to Rank Math getHead)
        mock.get(f"{base}/wp-json/wp/v2/pages", params={"page": "1"}).mock(
            return_value=httpx.Response(
                200,
                headers={"X-WP-TotalPages": "1"},
                json=[
                    {
                        "id": 201,
                        "type": "page",
                        "status": "publish",
                        "link": f"{base}/about/",
                        "slug": "about",
                        "title": {"rendered": "درباره ما"},
                        "excerpt": {"rendered": ""},
                        "date_gmt": "2026-09-01T08:00:00",
                        "modified_gmt": "2026-09-02T08:00:00",
                    }
                ],
            )
        )
        mock.get(f"{base}/wp-json/rankmath/v1/getHead").mock(
            return_value=httpx.Response(
                200,
                json={
                    "success": True,
                    "head": (
                        "<title>درباره فروشگاه</title>"
                        '<meta name="description" content="متای دریافت‌شده از getHead">'
                        f'<link rel="canonical" href="{base}/about/">'
                    ),
                },
            )
        )

        adapter = WordPressRestAdapter(base_url=base, username="icpe-bot", app_password="xxxx yyyy")
        check = await adapter.test_connection()
        assert check.ok is True
        assert check.details["auth"] == "app_password"

        content = await adapter.fetch_content(include_drafts=False)
        assert len(content) == 2

        post = content[0]
        assert post.content_type == "post"
        assert post.focus_keyword == "کفش کوهنوردی"
        assert post.rankmath_source == "rest_meta"
        assert post.meta_description == "توضیحات سئو رنک مث"
        assert post.categories == ["کوهنوردی"]

        page = content[1]
        assert page.content_type == "page"
        assert page.rankmath_source == "get_head"
        assert page.meta_description == "متای دریافت‌شده از getHead"
