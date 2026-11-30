# ICPE SEO Intelligence Architecture

## 1. Overview & System Boundaries

ICPE splits responsibilities cleanly between two layers:

- **Frontend (`src/`):** TanStack Start + React 19 + TypeScript + Tailwind CSS v4 (Persian RTL). Handles UI state, TanStack Query caching, and visual workflows. Holds **zero** integration secrets. When the FastAPI backend is reachable (`/api/v1/health`), Keyword Intelligence switches to **Live Mode**; otherwise it falls back to clearly badged `DemoBadge` mock data (`src/mocks/`).
- **Backend (`backend/src/icpe/`):** Python 3.13+ FastAPI service owning business logic, multi-tenant authorization, Fernet-encrypted integration credentials, WordPress/Rank Math/GSC adapters, PostgreSQL persistence, SEO analysis engines, and domain events.

## 2. Database Schema & Tenant Isolation (`backend/alembic/`)

Every domain table carries `tenant_id`, and every site-owned table carries `site_id` (`ON DELETE CASCADE` to `sites.id`).

| Table | Purpose | Key Constraints |
| --- | --- | --- |
| `tenants` | Workspace / tenant root | PK `id` |
| `sites` | Managed WordPress websites | Unique `(tenant_id, domain)` |
| `site_integrations` | Provider config + encrypted credentials | Unique `(site_id, provider)` |
| `content_pages` | Discovered WP posts/pages + Rank Math metadata | Unique `(site_id, content_type, external_id)` and `(site_id, url)` |
| `keyword_sources` | Attribution registry (`gsc`, `rankmath`, `manual`, future providers) | Unique `(site_id, provider)` |
| `keywords` | Normalized site keywords (`search_volume_value` NULL unless external provider connected) | Unique `(site_id, normalized_keyword)` |
| `page_keywords` | Keyword-to-page M2M mappings (`primary` / `secondary`) | Unique `(page_id, keyword_id)`; partial unique index enforcing max 1 non-rejected `primary` per page |
| `keyword_metrics` | Historical GSC/provider performance snapshots | Partial unique indexes preserving multi-period history |
| `search_intents` | Intent classifications + human review/override | Unique `(site_id, target_type, target_id)` |
| `topic_clusters` / `cluster_versions` | Topic clusters + versioned snapshots for undo | Unique `(site_id, version)` |
| `serp_snapshots` | Extensible SERP snapshot storage | Indexed `(tenant_id, site_id, keyword_id)` |
| `sync_jobs` / `sync_history` | Sync orchestration and per-provider audit logs | FK `sync_job_id` |
| `analysis_results` | Cannibalization, content gaps, weak pages | `source_basis` (`verified_data` vs `ai_assisted`) |
| `recommendations` | Actionable SEO recommendations with HITL approval | `origin` + `approval_status` |
| `domain_events` | Persistent domain event log (`site.sync.completed`, etc.) | Indexed `(tenant_id, site_id, event_type)` |

## 3. API Surface (`/api/v1`)

Interactive OpenAPI schema is served by FastAPI at `/docs` and `/openapi.json`:

- `GET /api/v1/health` — Database, Redis, and 9Router readiness
- `GET/POST /api/v1/sites`, `GET/PATCH /api/v1/sites/{site_id}`
- `PUT /api/v1/sites/{site_id}/integrations/{wordpress|rankmath|gsc}`
- `POST /api/v1/sites/{site_id}/sync`, `GET /api/v1/sites/{site_id}/sync/history`
- `GET /api/v1/sites/{site_id}/inventory`
- `GET/POST /api/v1/sites/{site_id}/keywords`, `PATCH .../status`, `GET .../{keyword_id}/metrics`
- `GET/POST /api/v1/sites/{site_id}/mappings`, `PATCH .../{mapping_id}/review`
- `GET /api/v1/sites/{site_id}/intent`, `POST .../classify`, `POST .../approve`, `POST .../{id}/override`, `POST .../{id}/reset`
- `GET/POST /api/v1/sites/{site_id}/clusters`, `POST .../auto|move|merge|split|undo`, `PATCH .../{id}|status`
- `GET /api/v1/sites/{site_id}/intelligence/dashboard|results|recommendations|events`, `POST .../analyze`, `POST .../recommendations/{id}/decide`

## 4. Extensibility & Future Phases

- **Search Volume Providers:** `NullSearchVolumeProvider` ensures GSC impressions are never misrepresented as search volume. Future Ahrefs, Semrush, or DataForSEO adapters implement `SearchVolumeProvider`.
- **LLM Gateway:** `NineRouterAdapter` connects to an external OpenAI-compatible 9Router endpoint when `NINE_ROUTER_BASE_URL` and `NINE_ROUTER_API_KEY` are configured, without running heavy local models.
- **Orchestration:** `DomainEvent` records prepare clean hooks for LangGraph agent workflows and n8n webhooks in subsequent phases.
