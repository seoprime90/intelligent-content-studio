"""API tests for AI Providers, Credential Redaction, Tenant Isolation, and Usage Endpoints."""

from __future__ import annotations

import httpx
import pytest
import respx
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_ai_providers_api_redacts_secrets_and_isolates_tenants(
    api_client: AsyncClient,
) -> None:
    headers_a = {"X-Tenant-Id": "tenant-ai-a"}
    headers_b = {"X-Tenant-Id": "tenant-ai-b"}

    # Tenant A lists seeded defaults
    caps = await api_client.get("/api/v1/ai/capabilities", headers=headers_a)
    assert caps.status_code == 200
    assert any(c["id"] == "decision_making" for c in caps.json())

    # Tenant A creates custom Jev provider with secret API key
    created = await api_client.post(
        "/api/v1/ai/providers",
        json={
            "vendor": "jev",
            "name": "Custom Jev A",
            "base_url": "https://api.typesafe.ai/v1",
            "api_key": "JEV-TOP-SECRET-999",
            "is_enabled": True,
        },
        headers=headers_a,
    )
    assert created.status_code == 201
    assert created.json()["has_credentials"] is True
    assert "JEV-TOP-SECRET-999" not in created.text

    prov_id = created.json()["id"]

    # Tenant A tests connection using mocked Jev endpoint
    with respx.mock() as mock:
        mock.post("https://api.typesafe.ai/v1/systemone").mock(
            return_value=httpx.Response(
                200,
                json={"model": "jev-latest", "nouls": {"alive": {"noul": 0.99}}},
            )
        )
        test_res = await api_client.post(f"/api/v1/ai/providers/{prov_id}/test", headers=headers_a)
        assert test_res.status_code == 200
        assert test_res.json()["ok"] is True
        assert test_res.json()["status"] == "healthy"

    # Tenant B cannot see or mutate Tenant A's provider
    list_b = await api_client.get("/api/v1/ai/providers", headers=headers_b)
    assert all(p["id"] != prov_id for p in list_b.json())

    cross_patch = await api_client.patch(
        f"/api/v1/ai/providers/{prov_id}",
        json={"is_enabled": False},
        headers=headers_b,
    )
    assert cross_patch.status_code == 404

    # Task profiles, usage, logs, and evaluations work cleanly
    profiles = await api_client.get("/api/v1/ai/task-profiles", headers=headers_a)
    assert profiles.status_code == 200
    assert any(tp["task_key"] == "intent_classification" for tp in profiles.json())

    eval_res = await api_client.post(
        "/api/v1/ai/evaluations",
        json={
            "task_key": "intent_classification",
            "dataset_name": "persian-seo-gold-50",
            "provider_name": "Custom Jev A",
            "model_key": "jev-latest",
            "sample_count": 50,
            "accuracy_score": 0.92,
            "avg_confidence": 0.88,
            "avg_latency_ms": 175.0,
            "total_cost_usd": 0.004,
        },
        headers=headers_a,
    )
    assert eval_res.status_code == 201
    assert eval_res.json()["accuracy_score"] == 0.92

    usage = await api_client.get("/api/v1/ai/usage", headers=headers_a)
    assert usage.status_code == 200
