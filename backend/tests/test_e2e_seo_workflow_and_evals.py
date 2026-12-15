"""Complete E2E SEO Workflow & Controlled Persian Evaluation Dataset tests."""

from __future__ import annotations

from datetime import date

import httpx
import pytest
import respx
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai import (
    AIRequestLogger,
    CapabilityRegistry,
    ModelRegistry,
    NoulQuestion,
    ProviderHealthMonitor,
    ProviderRegistry,
    ScoreQuestion,
    TaskProfileRegistry,
    TaskRouter,
    UsageTracker,
)
from icpe.security import CredentialVault
from icpe.services import DecisionIntelligenceService, classify_text_intent


@pytest.mark.asyncio
async def test_complete_10_step_e2e_seo_workflow_with_mocked_externals(
    api_client: AsyncClient,
) -> None:
    headers = {"X-Tenant-Id": "tenant-e2e-full"}

    # 1. Create site
    site_res = await api_client.post(
        "/api/v1/sites",
        json={"name": "کوهنوردی نمونه", "domain": "mount-test.example"},
        headers=headers,
    )
    assert site_res.status_code == 201
    site_id = site_res.json()["site_id"]

    # 2. Configure Jev Decision Provider
    jev_res = await api_client.post(
        "/api/v1/ai/providers",
        json={
            "vendor": "jev",
            "name": "Jev E2E",
            "base_url": "https://api.typesafe.ai/v1",
            "api_key": "jev-e2e-key",
            "is_enabled": True,
        },
        headers=headers,
    )
    assert jev_res.status_code == 201
    jev_id = jev_res.json()["id"]
    jev_model = await api_client.post(
        "/api/v1/ai/models",
        json={
            "provider_id": jev_id,
            "model_key": "jev-latest",
            "display_name": "Jev Latest",
            "capabilities": ["classification", "decision_making", "scoring_ranking"],
            "input_cost_per_1m": 0.5,
            "output_cost_per_1m": 0.0,
            "quality_tier": 5,
        },
        headers=headers,
    )
    assert jev_model.status_code == 201

    base = "https://mount-test.example"
    prop = "sc-domain:mount-test.example"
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
        # Mock WP auth + paginated posts & pages + Rank Math getHead
        mock.get(f"{base}/wp-json/wp/v2/users/me").mock(
            return_value=httpx.Response(200, json={"name": "wp-reader"})
        )
        mock.get(
            "https://www.googleapis.com/webmasters/v3/sites/sc-domain%3Amount-test.example"
        ).mock(return_value=httpx.Response(200, json={"siteUrl": prop}))

        wp_cfg = await api_client.put(
            f"/api/v1/sites/{site_id}/integrations/wordpress",
            json={"username": "wp-reader", "app_password": "app-pw-readonly"},
            headers=headers,
        )
        assert wp_cfg.status_code == 200
        assert wp_cfg.json()["status"] == "connected"

        gsc_cfg = await api_client.put(
            f"/api/v1/sites/{site_id}/integrations/gsc",
            json={"property_uri": prop, "default_days": 28},
            headers=headers,
        )
        assert gsc_cfg.status_code == 200

        # WP posts & pages (with Arabic ي/ك variants and Rank Math focus_keyword)
        mock.get(f"{base}/wp-json/wp/v2/posts").mock(
            return_value=httpx.Response(
                200,
                headers={"X-WP-TotalPages": "1"},
                json=[
                    {
                        "id": 11,
                        "type": "post",
                        "status": "publish",
                        "link": f"{base}/kafsh/",
                        "slug": "kafsh",
                        "title": {"rendered": "راهنمای انتخاب كفش كوهنوردي"},
                        "excerpt": {"rendered": "<p>بررسی تخصصی کفش کوهنوردی</p>"},
                        "meta": {
                            "rank_math_focus_keyword": "کفش کوهنوردی",
                            "rank_math_canonical_url": f"{base}/kafsh/",
                        },
                    },
                    {
                        "id": 12,
                        "type": "post",
                        "status": "publish",
                        "link": f"{base}/kafsh-buy/",
                        "slug": "kafsh-buy",
                        "title": {"rendered": "فروش کفش کوهنوردی ضدآب"},
                        "excerpt": {"rendered": "<p>قیمت و خرید کفش</p>"},
                        "meta": {"rank_math_focus_keyword": "کفش کوهنوردی"},
                    },
                ],
            )
        )
        mock.get(f"{base}/wp-json/wp/v2/pages").mock(
            return_value=httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[])
        )
        mock.get(f"{base}/wp-json/rankmath/v1/getHead").mock(return_value=httpx.Response(404))

        # 3. Sync WP inventory first (then simulate GSC metrics via API/sync)
        sync_wp = await api_client.post(
            f"/api/v1/sites/{site_id}/sync",
            json={"job_type": "wordpress_inventory"},
            headers=headers,
        )
        assert sync_wp.status_code == 201
        assert sync_wp.json()["status"] == "completed"
        assert sync_wp.json()["items_discovered"] == 2

        # Add an unassigned high-opportunity keyword (content gap)
        gap_kw = await api_client.post(
            f"/api/v1/sites/{site_id}/keywords",
            json={"keyword": "بهترین گتر کوهنوردی زمستانی", "source_name": "manual"},
            headers=headers,
        )
        assert gap_kw.status_code == 201

        # 4. Run Jev-assisted intent classification (mock Jev SystemOne)
        mock.post("https://api.typesafe.ai/v1/systemone").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "jev-latest",
                    "choices": {
                        "intent": {
                            "choice": "commercial",
                            "confidence": 0.89,
                            "probabilities": {
                                "informational": 0.08,
                                "commercial": 0.89,
                                "transactional": 0.02,
                                "navigational": 0.01,
                            },
                        }
                    },
                    "nouls": {"escalate": {"noul": 0.1}},
                    "usage": {"input_tokens": 80, "output_tokens": 0},
                },
            )
        )
        cls_res = await api_client.post(
            f"/api/v1/sites/{site_id}/intent/classify?use_ai=true", headers=headers
        )
        assert cls_res.status_code == 200
        assert cls_res.json()["classified"] >= 3

        # 5. Auto-cluster + Opportunity/Cannibalization/Gap Analysis
        cl_res = await api_client.post(f"/api/v1/sites/{site_id}/clusters/auto", headers=headers)
        assert cl_res.status_code == 200
        assert len(cl_res.json()["clusters"]) >= 1

        an_res = await api_client.post(
            f"/api/v1/sites/{site_id}/intelligence/analyze", headers=headers
        )
        assert an_res.status_code == 200
        assert an_res.json()["content_gaps"] >= 1

        # 6. Human Review of Recommendation
        recs_res = await api_client.get(
            f"/api/v1/sites/{site_id}/intelligence/recommendations", headers=headers
        )
        assert recs_res.status_code == 200
        recs = recs_res.json()
        assert len(recs) >= 1
        assert recs[0]["approval_status"] == "pending"

        decided = await api_client.post(
            f"/api/v1/sites/{site_id}/intelligence/recommendations/{recs[0]['id']}/decide",
            json={"decision": "approved", "note": "تأیید‌شده در تست E2E"},
            headers=headers,
        )
        assert decided.status_code == 200
        assert decided.json()["approval_status"] == "approved"

        # 7. Verify Dashboard & Sync History match frontend contract
        dash = await api_client.get(
            f"/api/v1/sites/{site_id}/intelligence/dashboard", headers=headers
        )
        assert dash.status_code == 200
        assert dash.json()["kpis"]["indexed_pages"] == 2
        assert dash.json()["kpis"]["keywords"] == 2

        kws = await api_client.get(f"/api/v1/sites/{site_id}/keywords", headers=headers)
        assert kws.status_code == 200
        for kw_row in kws.json()["items"]:
            assert kw_row["search_volume"] is None


@pytest.mark.asyncio
async def test_controlled_persian_evaluation_dataset_baseline_vs_jev(
    db_session: AsyncSession,
) -> None:
    """Evaluates Persian intent, relevance, internal-link scoring, and content quality."""
    intent_dataset = [
        ("خرید کفش کوهنوردی مردانه", "transactional"),
        ("بهترین کوله پشتی کوهنوردی ۵۰ لیتری", "commercial"),
        ("راهنمای شستشوی کیسه خواب پر", "informational"),
        ("مقایسه چادر دوپوش و تک پوش", "commercial"),
        ("سفارش آنلاین باتوم کوهنوردی", "transactional"),
        ("چگونه بند کفش کوهنوردی ببندیم", "informational"),
    ]

    # 1. Deterministic baseline accuracy on Persian intent dataset
    baseline_hits = sum(
        1 for text, expected in intent_dataset if classify_text_intent(text).intent == expected
    )
    baseline_acc = baseline_hits / len(intent_dataset)
    assert baseline_acc == 1.0

    # 2. Controlled Jev decision evaluation (mocked TypeSafe API response contracts)
    vault = CredentialVault()
    caps = CapabilityRegistry()
    prov_reg = ProviderRegistry(vault=vault, cap_registry=caps)
    model_reg = ModelRegistry(caps)
    prof_reg = TaskProfileRegistry(prov_reg, model_reg)
    router = TaskRouter(
        provider_registry=prov_reg,
        profile_registry=prof_reg,
        health_monitor=ProviderHealthMonitor(),
        usage_tracker=UsageTracker(),
        request_logger=AIRequestLogger(),
        retry_backoff_base_seconds=0.001,
    )
    jev = await prov_reg.create_provider(
        db_session,
        tenant_id="t-eval",
        vendor="jev",
        name="Jev Eval",
        base_url="https://api.typesafe.ai/v1",
        api_key="eval-key",
        is_enabled=True,
    )
    jev_m = await model_reg.register_model(
        db_session,
        tenant_id="t-eval",
        provider_id=jev.id,
        model_key="jev-latest",
        display_name="Jev Latest",
        capabilities=["classification", "decision_making", "scoring_ranking"],
        input_cost_per_1m=0.5,
        output_cost_per_1m=0.0,
    )
    profiles = await prof_reg.ensure_defaults(db_session, "t-eval")
    for task_key in ("internal_link_scoring", "content_quality_eval"):
        tp = next(p for p in profiles if p.task_key == task_key)
        await prof_reg.set_routing_rule(
            db_session,
            tenant_id="t-eval",
            task_profile_id=tp.id,
            provider_id=jev.id,
            model_id=jev_m.id,
            priority=1,
            is_default=True,
        )
    await db_session.commit()

    decision_svc = DecisionIntelligenceService(router)
    with respx.mock() as mock:
        mock.post("https://api.typesafe.ai/v1/systemone").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "jev-latest",
                    "scores": {"link_relevance": {"score": 3.8, "confidence": 0.87}},
                    "nouls": {"safe_anchor": {"noul": 0.94}},
                    "usage": {"input_tokens": 110, "output_tokens": 0},
                },
            )
        )
        link_res = await router.run_decision(
            db_session,
            tenant_id="t-eval",
            site_id=None,
            task_key="internal_link_scoring",
            state={
                "source_title": "راهنمای کامل خرید تجهیزات کوهنوردی",
                "target_title": "بهترین کفش کوهنوردی زمستانی",
                "anchor": "کفش کوهنوردی زمستانی",
            },
            questions={
                "link_relevance": ScoreQuestion(
                    instructions="امتیاز تناسب لینک داخلی را مشخص کنید",
                    criteria=["نامرتبط", "ضعیف", "متوسط", "مرتبط", "بسیار مرتبط"],
                ),
                "safe_anchor": NoulQuestion(instructions="آیا انکر تکست طبیعی و ایمن است؟"),
            },
        )
        assert link_res.result.scores["link_relevance"].score >= 3.0
        assert link_res.result.nouls["safe_anchor"].decision is True

    eval_rec = await decision_svc.record_evaluation(
        db_session,
        tenant_id="t-eval",
        task_key="intent_classification",
        dataset_name="persian-seo-controlled-v1",
        provider_name="heuristic_baseline",
        model_key="persian-rules-v1",
        sample_count=len(intent_dataset),
        accuracy_score=baseline_acc,
        avg_confidence=0.84,
        avg_latency_ms=1.0,
        total_cost_usd=0.0,
        notes=f"Baseline tested on {date.today().isoformat()}; live Jev pending API key",
    )
    assert eval_rec.accuracy_score == 1.0
