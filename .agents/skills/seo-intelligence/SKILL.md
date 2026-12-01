---
name: seo-intelligence
description: >-
  Guides ICPE Keyword & SEO Intelligence pipelines across backend engines and
  frontend `/keywords/*` views. Use when working on GSC sync, keyword mapping,
  search intent, topic clustering, opportunity scoring, or cannibalization/gap analysis.
---

# SEO Intelligence

## Scope & Responsibilities
- Covers backend engines (`services/sync_service.py`, `mapping_service.py`, `intent_service.py`, `clustering_service.py`, `analysis_service.py`, `approval_service.py`, `integrations/gsc.py`, `integrations/volume.py`) and frontend KI UI (`src/features/keywords/`).

## When to Use
- Modifying keyword normalization, primary/secondary page mappings, intent classification, clustering/undo, opportunity scoring, or HITL recommendations.

## Engineering Standards
- **Never fabricate search volume**: when no external volume provider is connected, `NullSearchVolumeProvider` leaves `search_volume_value = NULL` (`نامشخص`). GSC `impressions` must never be labeled or scored as search volume.
- Enforce mapping integrity: at most one non-rejected `primary` keyword per `ContentPage` (DB partial unique index + `MappingService`).
- Separate `source_basis` (`verified_data` vs `ai_assisted`) on `analysis_results` and preserve human-in-the-loop (HITL) `approval_status` / `override` workflows for intent and recommendations.
- Keep `TopicCluster` mutations versioned (`cluster_versions`) so `undo` remains deterministic.
- In `src/features/keywords/`, share active site via `SiteProvider` and keep per-site mutations isolated in pure reducers (`src/features/keywords/ki/kiReducers.ts`).

## Implementation Procedures
1. Trace data flow: `SyncService` (WP + GSC) -> `keywords` / `keyword_metrics` -> `MappingService` -> `IntentService` -> `ClusteringService` -> `AnalysisService` (`compute_opportunity_score`, cannibalization, content gaps, weak pages).
2. Keep Persian + English stop words and intent modifiers consistent across `intent_service.py` and `clustering_service.py`.
3. Update corresponding DTO mappers in `src/lib/api/icpeClient.ts` and UI components under `src/features/keywords/`.

## Testing Requirements
- Backend engines & rules:
  `cd backend && uv run pytest tests/test_gsc_adapter.py tests/test_mapping_rules.py tests/test_intelligence_engines.py tests/test_sync_dedup.py`
- Frontend KI reducers & client tests:
  `npm test` (`src/test/keyword-ui02.test.ts`, `src/test/keyword-sites.test.ts`, `src/test/icpe-api-client.test.ts`).

## Security Constraints
- GSC credentials use read-only scope (`https://www.googleapis.com/auth/webmasters.readonly`) via encrypted Service Account JSON.
- All KI endpoints validate `tenant_id` ownership of `site_id` before returning metrics or applying overrides.

## References
- [docs/architecture/seo-intelligence-architecture.md](../../../docs/architecture/seo-intelligence-architecture.md)
- [backend/src/icpe/services/analysis_service.py](../../../backend/src/icpe/services/analysis_service.py)
- [backend/src/icpe/services/intent_service.py](../../../backend/src/icpe/services/intent_service.py)
- [src/features/keywords/SiteContext.tsx](../../../src/features/keywords/SiteContext.tsx)
