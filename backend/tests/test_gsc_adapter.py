"""Google Search Console adapter tests."""

from __future__ import annotations

from datetime import date

import httpx
import pytest
import respx

from icpe.integrations.gsc import GoogleSearchConsoleAdapter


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
