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
    with respx.mock(assert_all_called=False) as mock:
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


@pytest.mark.asyncio
async def test_dynamic_ai_model_config_capability_validation_and_audit(
    api_client: AsyncClient,
) -> None:
    headers = {"X-Tenant-Id": "tenant-dyn-cfg"}
    provs_res = await api_client.get("/api/v1/ai/providers", headers=headers)
    assert provs_res.status_code == 200
    provs = {p["vendor"]: p for p in provs_res.json()}

    nr = provs["9router"]
    jev = provs["jev"]
    nr_models = {m["model_key"]: m for m in nr["models"]}
    assert "Claude-Gemini" in nr_models
    assert "Claude-GPT" in nr_models
    assert len(jev["models"]) >= 1
    jev_model = jev["models"][0]

    profiles_res = await api_client.get("/api/v1/ai/task-profiles", headers=headers)
    assert profiles_res.status_code == 200
    by_key = {tp["task_key"]: tp for tp in profiles_res.json()}
    for required_task in (
        "content_generation",
        "structured_generation",
        "keyword_research",
        "intent_classification",
        "keyword_mapping_eval",
        "internal_link_scoring",
        "content_quality_eval",
    ):
        assert required_task in by_key

    # Structured generation defaults to 9Router primary + Claude-Gemini fallback
    sg = by_key["structured_generation"]
    assert sg["routing_rules"][0]["provider_id"] == nr["id"]
    assert sg["fallback_rules"][0]["fallback_model_id"] == nr_models["Claude-Gemini"]["id"]

    # Incompatible capability rejection: Jev does not support text_generation
    bad = await api_client.patch(
        f"/api/v1/ai/task-profiles/{by_key['content_generation']['id']}",
        json={"primary_provider_id": jev["id"], "primary_model_id": jev_model["id"]},
        headers=headers,
    )
    assert bad.status_code == 409

    # Valid dynamic reassignment + fallback toggle persisted & audited
    upd = await api_client.patch(
        f"/api/v1/ai/task-profiles/{by_key['content_generation']['id']}",
        json={
            "primary_provider_id": nr["id"],
            "primary_model_id": nr_models["Claude-GPT"]["id"],
            "fallback_enabled": False,
        },
        headers=headers,
    )
    assert upd.status_code == 200
    assert upd.json()["routing_rules"][0]["model_id"] == nr_models["Claude-GPT"]["id"]
    assert upd.json()["fallback_rules"][0]["is_enabled"] is False

    # Model-level health test without leaking secrets
    await api_client.patch(
        f"/api/v1/ai/providers/{nr['id']}",
        json={"base_url": "https://router.example/v1", "api_key": "nr-secret", "is_enabled": True},
        headers=headers,
    )
    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://router.example/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "Claude-GPT",
                    "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                },
            )
        )
        mtest = await api_client.post(
            f"/api/v1/ai/models/{nr_models['Claude-GPT']['id']}/test", headers=headers
        )
        assert mtest.status_code == 200
        assert mtest.json()["ok"] is True

    audits = await api_client.get("/api/v1/ai/audit-logs", headers=headers)
    assert audits.status_code == 200
    actions = [a["payload"].get("action") for a in audits.json()]
    assert "task_profile_updated" in actions
    assert "provider_updated" in actions
    assert "nr-secret" not in audits.text


@pytest.mark.asyncio
async def test_9router_model_discovery_registration_and_tenant_isolation(
    api_client: AsyncClient,
) -> None:
    headers_a = {"X-Tenant-Id": "tenant-nr-discover-a"}
    headers_b = {"X-Tenant-Id": "tenant-nr-discover-b"}

    provs_res = await api_client.get("/api/v1/ai/providers", headers=headers_a)
    assert provs_res.status_code == 200
    nr = next(p for p in provs_res.json() if p["vendor"] == "9router")

    # Unconfigured credentials return not_configured cleanly
    unconf = await api_client.post(
        f"/api/v1/ai/providers/{nr['id']}/discover-models",
        headers=headers_a,
    )
    assert unconf.status_code == 200
    assert unconf.json()["ok"] is False
    assert unconf.json()["status"] == "not_configured"

    # Configure 9Router credentials in CredentialVault
    upd = await api_client.patch(
        f"/api/v1/ai/providers/{nr['id']}",
        json={
            "base_url": "https://router.bynara.id/v1",
            "api_key": "nr-discover-secret-key",
            "is_enabled": True,
        },
        headers=headers_a,
    )
    assert upd.status_code == 200
    assert upd.json()["has_credentials"] is True

    # Discover models from /v1/models and register exact DeepSeek model ID
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://router.bynara.id/v1/models").mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "Claude-GPT", "owned_by": "9router"},
                        {"id": "deepseek-chat", "owned_by": "deepseek"},
                        {"id": "deepseek-chat", "owned_by": "deepseek"},
                    ]
                },
            )
        )
        disc = await api_client.post(
            f"/api/v1/ai/providers/{nr['id']}/discover-models",
            headers=headers_a,
        )
        assert disc.status_code == 200
        body = disc.json()
        assert body["ok"] is True
        assert body["status"] == "ok"
        assert "nr-discover-secret-key" not in disc.text
        by_id = {m["id"]: m for m in body["models"]}
        assert list(by_id.keys()) == ["Claude-GPT", "deepseek-chat"]
        assert by_id["Claude-GPT"]["already_registered"] is True
        assert by_id["deepseek-chat"]["already_registered"] is False
        assert by_id["deepseek-chat"]["owned_by"] == "deepseek"

    # Cross-tenant discovery must return 404
    cross = await api_client.post(
        f"/api/v1/ai/providers/{nr['id']}/discover-models",
        headers=headers_b,
    )
    assert cross.status_code == 404

    # Register discovered DeepSeek model and test it independently
    reg = await api_client.post(
        "/api/v1/ai/models",
        json={
            "provider_id": nr["id"],
            "model_key": "deepseek-chat",
            "display_name": "DeepSeek Chat",
            "capabilities": ["text_generation"],
            "quality_tier": 4,
        },
        headers=headers_a,
    )
    assert reg.status_code == 201
    deepseek_id = reg.json()["id"]

    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://router.bynara.id/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "deepseek-chat",
                    "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                },
            )
        )
        mtest = await api_client.post(
            f"/api/v1/ai/models/{deepseek_id}/test",
            headers=headers_a,
        )
        assert mtest.status_code == 200
        assert mtest.json()["ok"] is True
        assert mtest.json()["status"] == "healthy"


@pytest.mark.asyncio
async def test_model_routing_default_assignment_explicit_resolution_and_test_endpoint(
    api_client: AsyncClient,
) -> None:
    headers_a = {"X-Tenant-Id": "tenant-routing-a"}
    headers_b = {"X-Tenant-Id": "tenant-routing-b"}

    provs_res = await api_client.get("/api/v1/ai/providers", headers=headers_a)
    assert provs_res.status_code == 200
    nr = next(p for p in provs_res.json() if p["vendor"] == "9router")

    await api_client.patch(
        f"/api/v1/ai/providers/{nr['id']}",
        json={
            "base_url": "https://router.bynara.id/v1",
            "api_key": "nr-routing-secret-key",
            "is_enabled": True,
        },
        headers=headers_a,
    )

    reg_ds = await api_client.post(
        "/api/v1/ai/models",
        json={
            "provider_id": nr["id"],
            "model_key": "deepseek-chat",
            "display_name": "DeepSeek Chat",
            "capabilities": ["text_generation", "reasoning"],
            "quality_tier": 4,
        },
        headers=headers_a,
    )
    assert reg_ds.status_code == 201
    ds_id = reg_ds.json()["id"]

    # Assign default model across compatible task profiles (replacing seeded default)
    assign_res = await api_client.post(
        "/api/v1/ai/task-profiles/default-model",
        json={"provider_id": nr["id"], "model_id": ds_id, "overwrite_existing": True},
        headers=headers_a,
    )
    assert assign_res.status_code == 200
    assign_body = assign_res.json()
    assert assign_body["model_key"] == "deepseek-chat"
    assert "content_generation" in assign_body["updated_profile_keys"]
    assert "image_generation" in assign_body["skipped_profile_keys"]

    profiles_res = await api_client.get("/api/v1/ai/task-profiles", headers=headers_a)
    assert profiles_res.status_code == 200
    content_prof = next(p for p in profiles_res.json() if p["task_key"] == "content_generation")

    # Test routing resolves deepseek-chat deterministically without leaking secrets
    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://router.bynara.id/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "deepseek-chat",
                    "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                },
            )
        )
        rtest = await api_client.post(
            f"/api/v1/ai/task-profiles/{content_prof['id']}/test-routing",
            headers=headers_a,
        )
        assert rtest.status_code == 200
        rbody = rtest.json()
        assert rbody["ok"] is True
        assert rbody["resolved_model_key"] == "deepseek-chat"
        assert rbody["used_fallback"] is False
        assert "nr-routing-secret-key" not in rtest.text

    # Cross-tenant routing test & default-model assignment return 404
    cross_test = await api_client.post(
        f"/api/v1/ai/task-profiles/{content_prof['id']}/test-routing",
        headers=headers_b,
    )
    assert cross_test.status_code == 404

    cross_default = await api_client.post(
        "/api/v1/ai/task-profiles/default-model",
        json={"provider_id": nr["id"], "model_id": ds_id},
        headers=headers_b,
    )
    assert cross_default.status_code == 404

    # If the configured primary provider is disabled and fallback is off,
    # routing must fail explicitly (no_route) instead of silently switching providers
    await api_client.patch(
        f"/api/v1/ai/task-profiles/{content_prof['id']}",
        json={"fallback_enabled": False},
        headers=headers_a,
    )
    await api_client.patch(
        f"/api/v1/ai/providers/{nr['id']}",
        json={"is_enabled": False},
        headers=headers_a,
    )
    no_route = await api_client.post(
        f"/api/v1/ai/task-profiles/{content_prof['id']}/test-routing",
        headers=headers_a,
    )
    assert no_route.status_code == 200
    assert no_route.json()["ok"] is False
    assert no_route.json()["status"] == "no_route"

    # Audit completeness: both healthy and no_route routing tests are persisted cleanly
    audits = await api_client.get("/api/v1/ai/audit-logs", headers=headers_a)
    assert audits.status_code == 200
    rt_events = [
        a["payload"] for a in audits.json() if a["payload"].get("action") == "routing_tested"
    ]
    statuses = {e.get("status") for e in rt_events}
    assert {"healthy", "no_route"}.issubset(statuses)
    assert "nr-routing-secret-key" not in audits.text


@pytest.mark.asyncio
async def test_global_default_preserves_explicit_rules_and_deactivates_secondaries_on_overwrite(
    api_client: AsyncClient,
) -> None:
    headers = {"X-Tenant-Id": "tenant-routing-multi"}
    provs_res = await api_client.get("/api/v1/ai/providers", headers=headers)
    assert provs_res.status_code == 200
    nr = next(p for p in provs_res.json() if p["vendor"] == "9router")

    await api_client.patch(
        f"/api/v1/ai/providers/{nr['id']}",
        json={
            "base_url": "https://router.bynara.id/v1",
            "api_key": "nr-multi-secret",
            "is_enabled": True,
        },
        headers=headers,
    )

    m_high = (
        await api_client.post(
            "/api/v1/ai/models",
            json={
                "provider_id": nr["id"],
                "model_key": "gpt-4o-high",
                "display_name": "GPT-4o High",
                "capabilities": ["text_generation"],
                "quality_tier": 5,
            },
            headers=headers,
        )
    ).json()
    m_ds = (
        await api_client.post(
            "/api/v1/ai/models",
            json={
                "provider_id": nr["id"],
                "model_key": "deepseek-chat",
                "display_name": "DeepSeek Chat",
                "capabilities": ["text_generation"],
                "quality_tier": 3,
            },
            headers=headers,
        )
    ).json()

    profiles_res = await api_client.get("/api/v1/ai/task-profiles", headers=headers)
    content_prof = next(p for p in profiles_res.json() if p["task_key"] == "content_generation")

    # Configure two primary rules on content_generation (simulating multiple primaries)
    await api_client.patch(
        f"/api/v1/ai/task-profiles/{content_prof['id']}",
        json={"primary_provider_id": nr["id"], "primary_model_id": m_high["id"]},
        headers=headers,
    )
    await api_client.post(
        f"/api/v1/ai/task-profiles/{content_prof['id']}/routing-rules",
        json={
            "provider_id": nr["id"],
            "model_id": m_high["id"],
            "priority": 2,
            "is_default": False,
            "is_enabled": True,
        },
        headers=headers,
    )

    # overwrite_existing=False must preserve owner-configured content_generation
    assign_preserve = await api_client.post(
        "/api/v1/ai/task-profiles/default-model",
        json={"provider_id": nr["id"], "model_id": m_ds["id"], "overwrite_existing": False},
        headers=headers,
    )
    assert assign_preserve.status_code == 200
    assert "content_generation" in assign_preserve.json()["skipped_profile_keys"]

    # overwrite_existing=True updates content_generation and deactivates secondary primary rules
    assign_overwrite = await api_client.post(
        "/api/v1/ai/task-profiles/default-model",
        json={"provider_id": nr["id"], "model_id": m_ds["id"], "overwrite_existing": True},
        headers=headers,
    )
    assert assign_overwrite.status_code == 200
    assert "content_generation" in assign_overwrite.json()["updated_profile_keys"]

    # Verify routing resolves deepseek-chat (not the higher-tier deactivated gpt-4o-high)
    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://router.bynara.id/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "deepseek-chat",
                    "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                },
            )
        )
        rtest = await api_client.post(
            f"/api/v1/ai/task-profiles/{content_prof['id']}/test-routing",
            headers=headers,
        )
        assert rtest.status_code == 200
        assert rtest.json()["ok"] is True
        assert rtest.json()["resolved_model_key"] == "deepseek-chat"
        primaries = [c for c in rtest.json()["candidates"] if not c["is_fallback"]]
        assert len(primaries) == 1
        assert primaries[0]["model_key"] == "deepseek-chat"


@pytest.mark.asyncio
async def test_routing_test_selects_first_primary_and_first_fallback_with_multiple_primaries(
    api_client: AsyncClient,
) -> None:
    headers = {"X-Tenant-Id": "tenant-routing-fb"}
    provs_res = await api_client.get("/api/v1/ai/providers", headers=headers)
    assert provs_res.status_code == 200
    nr = next(p for p in provs_res.json() if p["vendor"] == "9router")

    # Configure 9Router as fallback provider with valid credentials
    await api_client.patch(
        f"/api/v1/ai/providers/{nr['id']}",
        json={
            "base_url": "https://router.bynara.id/v1",
            "api_key": "nr-fb-secret",
            "is_enabled": True,
        },
        headers=headers,
    )
    m_fb = (
        await api_client.post(
            "/api/v1/ai/models",
            json={
                "provider_id": nr["id"],
                "model_key": "deepseek-fallback",
                "display_name": "DeepSeek Fallback",
                "capabilities": ["text_generation"],
                "quality_tier": 3,
            },
            headers=headers,
        )
    ).json()

    # Create two OpenAI primary providers (first unconfigured, second configured)
    p_unconf = (
        await api_client.post(
            "/api/v1/ai/providers",
            json={
                "vendor": "openai",
                "name": "Primary Unconfigured",
                "base_url": "https://api.primary-a.example/v1",
                "is_enabled": True,
            },
            headers=headers,
        )
    ).json()
    m_p1 = (
        await api_client.post(
            "/api/v1/ai/models",
            json={
                "provider_id": p_unconf["id"],
                "model_key": "primary-model-a",
                "display_name": "Primary A",
                "capabilities": ["text_generation"],
                "quality_tier": 5,
            },
            headers=headers,
        )
    ).json()

    p_second = (
        await api_client.post(
            "/api/v1/ai/providers",
            json={
                "vendor": "openai",
                "name": "Primary Second",
                "base_url": "https://api.primary-b.example/v1",
                "api_key": "primary-b-secret",
                "is_enabled": True,
            },
            headers=headers,
        )
    ).json()
    m_p2 = (
        await api_client.post(
            "/api/v1/ai/models",
            json={
                "provider_id": p_second["id"],
                "model_key": "primary-model-b",
                "display_name": "Primary B",
                "capabilities": ["text_generation"],
                "quality_tier": 4,
            },
            headers=headers,
        )
    ).json()

    profiles_res = await api_client.get("/api/v1/ai/task-profiles", headers=headers)
    content_prof = next(p for p in profiles_res.json() if p["task_key"] == "content_generation")

    # Configure Primary A (priority 1), Primary B (priority 2), and 9Router Fallback
    await api_client.patch(
        f"/api/v1/ai/task-profiles/{content_prof['id']}",
        json={
            "routing_preference": "balanced",
            "primary_provider_id": p_unconf["id"],
            "primary_model_id": m_p1["id"],
            "fallback_enabled": True,
            "fallback_provider_id": nr["id"],
            "fallback_model_id": m_fb["id"],
        },
        headers=headers,
    )
    await api_client.post(
        f"/api/v1/ai/task-profiles/{content_prof['id']}/routing-rules",
        json={
            "provider_id": p_second["id"],
            "model_id": m_p2["id"],
            "priority": 2,
            "is_default": False,
            "is_enabled": True,
        },
        headers=headers,
    )

    # Case 1: First primary has missing credentials -> probes fallback instead of second primary
    with respx.mock(assert_all_called=False) as mock:
        fb_route = mock.post("https://router.bynara.id/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "deepseek-fallback",
                    "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                },
            )
        )
        rtest1 = await api_client.post(
            f"/api/v1/ai/task-profiles/{content_prof['id']}/test-routing",
            headers=headers,
        )
        assert rtest1.status_code == 200
        b1 = rtest1.json()
        assert b1["ok"] is True
        assert b1["used_fallback"] is True
        assert b1["resolved_model_key"] == "deepseek-fallback"
        assert fb_route.called
        assert len([c for c in b1["candidates"] if not c["is_fallback"]]) >= 2

    # Case 2: First primary has credentials but fails probe -> probes fallback, not second primary
    await api_client.patch(
        f"/api/v1/ai/providers/{p_unconf['id']}",
        json={"api_key": "primary-a-secret"},
        headers=headers,
    )
    with respx.mock(assert_all_called=False) as mock:
        p1_route = mock.post("https://api.primary-a.example/v1/chat/completions").mock(
            return_value=httpx.Response(500, json={"error": "upstream failure"})
        )
        p2_route = mock.post("https://api.primary-b.example/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": []})
        )
        fb_route = mock.post("https://router.bynara.id/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "deepseek-fallback",
                    "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                },
            )
        )
        rtest2 = await api_client.post(
            f"/api/v1/ai/task-profiles/{content_prof['id']}/test-routing",
            headers=headers,
        )
        assert rtest2.status_code == 200
        b2 = rtest2.json()
        assert b2["ok"] is True
        assert b2["used_fallback"] is True
        assert b2["resolved_model_key"] == "deepseek-fallback"
        assert p1_route.called
        assert not p2_route.called
        assert fb_route.called
        assert "primary-a-secret" not in rtest2.text
        assert "nr-fb-secret" not in rtest2.text


@pytest.mark.asyncio
async def test_update_ai_model_pricing_capabilities_toggle_and_isolation(
    api_client: AsyncClient,
) -> None:
    headers_a = {"X-Tenant-Id": "tenant-model-upd-a"}
    headers_b = {"X-Tenant-Id": "tenant-model-upd-b"}

    provs_res = await api_client.get("/api/v1/ai/providers", headers=headers_a)
    assert provs_res.status_code == 200
    nr = next(p for p in provs_res.json() if p["vendor"] == "9router")

    reg = await api_client.post(
        "/api/v1/ai/models",
        json={
            "provider_id": nr["id"],
            "model_key": "deepseek-chat",
            "display_name": "DeepSeek Chat",
            "capabilities": ["text_generation"],
            "quality_tier": 3,
        },
        headers=headers_a,
    )
    assert reg.status_code == 201
    model_id = reg.json()["id"]

    # Update pricing, context_window, display_name, quality_tier, and toggle is_enabled
    upd = await api_client.patch(
        f"/api/v1/ai/models/{model_id}",
        json={
            "display_name": "DeepSeek V3",
            "quality_tier": 5,
            "input_cost_per_1m": 0.27,
            "output_cost_per_1m": 1.10,
            "context_window": 128000,
            "is_enabled": False,
        },
        headers=headers_a,
    )
    assert upd.status_code == 200
    body = upd.json()
    assert body["model_key"] == "deepseek-chat"
    assert body["display_name"] == "DeepSeek V3"
    assert body["quality_tier"] == 5
    assert body["input_cost_per_1m"] == 0.27
    assert body["output_cost_per_1m"] == 1.10
    assert body["context_window"] == 128000
    assert body["is_enabled"] is False

    # Reject capability not declared by provider
    bad_cap = await api_client.patch(
        f"/api/v1/ai/models/{model_id}",
        json={"capabilities": ["image_generation"]},
        headers=headers_a,
    )
    assert bad_cap.status_code == 409

    # Cross-tenant PATCH returns 404
    cross = await api_client.patch(
        f"/api/v1/ai/models/{model_id}",
        json={"is_enabled": True},
        headers=headers_b,
    )
    assert cross.status_code == 404

    audits = await api_client.get("/api/v1/ai/audit-logs", headers=headers_a)
    assert audits.status_code == 200
    assert any(a["payload"].get("action") == "model_updated" for a in audits.json())
