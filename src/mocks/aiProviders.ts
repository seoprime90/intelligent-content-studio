/**
 * Demo-only AI Provider & Task Profile preview when FastAPI is offline.
 * Never claims any provider is connected.
 */
import type { AiProviderDto, AiTaskProfileDto, AiUsageSummaryDto } from "@/lib/api/icpeClient";

export const DEMO_AI_PROVIDERS: AiProviderDto[] = [
  {
    id: "demo-aip-jev",
    tenant_id: "tenant-demo-001",
    vendor: "jev",
    name: "TypeSafe Jev (Decision Intelligence)",
    adapter_type: "jev",
    base_url: "https://api.typesafe.ai/v1",
    is_enabled: false,
    health_status: "not_configured",
    failure_count: 0,
    has_credentials: false,
    last_checked_at: null,
    last_error: null,
    capabilities: ["classification", "decision_making", "scoring_ranking"],
    models: [
      {
        id: "demo-m-jev",
        provider_id: "demo-aip-jev",
        model_key: "jev-latest",
        display_name: "Jev System One (Latest)",
        capabilities: ["classification", "decision_making", "scoring_ranking"],
        context_window: null,
        input_cost_per_1m: 0.5,
        output_cost_per_1m: 0.0,
        avg_latency_ms: 180,
        quality_tier: 5,
        is_enabled: true,
      },
    ],
  },
  {
    id: "demo-aip-9router",
    tenant_id: "tenant-demo-001",
    vendor: "9router",
    name: "9Router Gateway",
    adapter_type: "9router",
    base_url: "",
    is_enabled: false,
    health_status: "not_configured",
    failure_count: 0,
    has_credentials: false,
    last_checked_at: null,
    last_error: null,
    capabilities: [
      "text_generation",
      "reasoning",
      "structured_extraction",
      "classification",
      "decision_making",
      "scoring_ranking",
      "embeddings",
    ],
    models: [
      {
        id: "demo-m-9r",
        provider_id: "demo-aip-9router",
        model_key: "gpt-4o-mini",
        display_name: "9Router Default LLM",
        capabilities: [
          "text_generation",
          "reasoning",
          "structured_extraction",
          "classification",
          "decision_making",
          "scoring_ranking",
          "embeddings",
        ],
        context_window: 128000,
        input_cost_per_1m: null,
        output_cost_per_1m: null,
        avg_latency_ms: 650,
        quality_tier: 4,
        is_enabled: true,
      },
    ],
  },
];

export const DEMO_AI_TASK_PROFILES: AiTaskProfileDto[] = [
  {
    id: "demo-tp-intent",
    tenant_id: "tenant-demo-001",
    task_key: "intent_classification",
    name: "Search Intent Classification",
    required_capability: "classification",
    routing_preference: "quality_first",
    confidence_threshold: 0.72,
    max_budget_usd_daily: null,
    timeout_seconds: 20,
    max_retries: 2,
    routing_rules: [
      {
        id: "demo-rr-1",
        provider_id: "demo-aip-jev",
        model_id: "demo-m-jev",
        priority: 1,
        is_default: true,
        is_enabled: true,
      },
    ],
    fallback_rules: [
      {
        id: "demo-fb-1",
        from_provider_id: "demo-aip-jev",
        fallback_provider_id: "demo-aip-9router",
        fallback_model_id: "demo-m-9r",
        priority: 1,
        is_enabled: true,
      },
    ],
  },
  {
    id: "demo-tp-article",
    tenant_id: "tenant-demo-001",
    task_key: "persian_article_generation",
    name: "Persian Article Generation",
    required_capability: "text_generation",
    routing_preference: "quality_first",
    confidence_threshold: 0.7,
    max_budget_usd_daily: null,
    timeout_seconds: 20,
    max_retries: 2,
    routing_rules: [
      {
        id: "demo-rr-2",
        provider_id: "demo-aip-9router",
        model_id: "demo-m-9r",
        priority: 1,
        is_default: true,
        is_enabled: true,
      },
    ],
    fallback_rules: [],
  },
];

export const DEMO_AI_USAGE: AiUsageSummaryDto = {
  days: 30,
  total_requests: 0,
  total_input_tokens: 0,
  total_output_tokens: 0,
  measured_cost_usd: 0,
  estimated_cost_usd: 0,
  by_provider: [],
};
