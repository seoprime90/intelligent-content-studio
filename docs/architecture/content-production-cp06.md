# CP-06: Operational Analytics, Reporting & Workspace Administration — Technical Architecture Blueprint v1.1

- **Status:** **Completed** — CP06-PR1–PR5 implemented and merged (PRs #44–#48); post-delivery defect DEF-CP06-01 fixed and merged in PR #49. The original sections below preserve the approved architecture and implementation plan; final delivery evidence is recorded in §6.
- **Product Owner Decisions (2026-12-08):** Scope approved (`/`, `/reports`, `/settings`); report RBAC split; hardened CSV formula-injection handling; read-only virtual defaults for settings GET. These decisions are binding constraints for CP06 implementation.
- **Date:** 2026-12-08
- **Base `main` SHA:** `1f9a8b58f57c038583ea47716800570a3f0589ae` (`CP-06` and DEF-CP06-01 merged)
- **Prerequisites:** `AUTH-01`–`AUTH-07`, `CP-01`–`CP-05`, Multi-Provider AI, Keyword & SEO Intelligence
- **Governing ADRs:**
  - [ADR-001: Frontend Stack](../adr/ADR-001-frontend-stack.md)
  - [ADR-002: Backend Multi-Tenancy](../adr/ADR-002-backend-multitenancy.md)
  - [ADR-004: Multi-Provider AI Architecture](../adr/ADR-004-multi-provider-ai-architecture.md)
  - [ADR-005: Internal Auth Architecture](../adr/ADR-005-internal-auth-architecture.md)

---

## 1. Evidence-Based Scope Selection

With `CP-01` through `CP-05` merged, the end-to-end content production pipeline (**Brief → Article → Media → SEO → WordPress Draft**) is complete. Inspection of the current codebase (`src/config/navigation.ts`, `src/routes/*.tsx`, `src/features/overview/OverviewPage.tsx`, and `docs/operations/project-status.md`) shows four remaining UI/product gaps:

1. **`/` (`OverviewPage.tsx`):** Authenticated non-demo workspaces currently render a static placeholder card stating that live production metrics and service status will appear once dashboard reporting is enabled.
2. **`/reports` (`src/routes/reports.tsx`):** Currently a `PlaceholderPage` for team productivity, search performance (GSC), and report export.
3. **`/settings` (`src/routes/settings.tsx`):** Currently a `PlaceholderPage` (`allowedRoles: ["owner", "admin"]`) for workspace profile, users/roles, and content/locale defaults, even though `backend/src/icpe/api/v1/tenants.py` already implements `/members` and `/invitations`.
4. **`/workflows` (`src/routes/workflows.tsx`):** Currently a `PlaceholderPage` for multi-step hybrid orchestration (`LangGraph`, `n8n`, `Redis`), which requires new external runtime/webhook infrastructure and a dedicated security boundary.

**Recommended CP-06 Scope:** **Operational Analytics, Live Overview, Exportable Reports & Workspace Settings (`/`, `/reports`, `/settings`)**, because all underlying domain data (`content_projects`, `content_briefs`, `articles`, `ai_usage_logs`, `wordpress_post_mappings`, `wordpress_sync_jobs`, `media_assets`, `keyword_metrics`, `content_pages`, `sync_jobs`, `tenant_memberships`, `tenant_invitations`) already resides in PostgreSQL under `FORCE RLS`. No new external services or worker runtimes are required.

**Deferred Beyond CP-06:**
- **CP-07:** Multi-Step Workflow Orchestration (`/workflows` — LangGraph + n8n hybrid automation).
- **AUTH-08 (Orthogonal Pre-Launch Gate):** Target container cgroup Argon2id benchmark, `--forwarded-allow-ips` proxy E2E validation, and launch security regression gates.

---

## 2. Component Architecture & Data Flow

```mermaid
flowchart LR
  UI_OV["/ (Live Overview)"] -->|"GET /api/v1/reports/overview"| API["FastAPI /api/v1/reports & /tenants/settings"]
  UI_RP["/reports (Analytics & Export)"] -->|"GET /api/v1/reports/production, /search, /export"| API
  UI_ST["/settings (Workspace & Team)"] -->|"GET/PATCH /api/v1/tenants/settings + /members + /invitations"| API
  API -->|"get_tenant_db() + FORCE RLS"| PG["PostgreSQL 17 (Existing Domain Tables + tenant_settings)"]
  API -->|"Health / Worker Heartbeat Read"| Redis["Redis"]
```

### Architectural Invariants
- **Strict Tenant Isolation:** Every reporting query and settings read/write executes inside `get_tenant_db()` with `app.current_tenant_id` set and PostgreSQL `FORCE ROW LEVEL SECURITY` enforced.
- **No Unbounded Queries:** All reporting endpoints enforce explicit `date_from`/`date_to` bounds (default `30d`, max `365d`) and pagination/top-N limits (`<= 100`).
- **CSV Export Safety:** `/api/v1/reports/export` streams UTF-8 BOM CSV (`text/csv; charset=utf-8`) for Persian Excel compatibility. Before serialization, sanitize untrusted text cells: inspect the first non-whitespace/control character and prefix the original cell text with `'` when it is `=`, `+`, `-`, or `@`; also neutralize text cells beginning with tab, CR, or LF. Preserve typed numeric values, including legitimate negative numbers, as numeric values. CSV quoting alone is not a mitigation. Apply this sanitizer consistently to every CSV export path.
- **No Secret Leakage:** Platform service status in `/reports/overview` reports connection health/configured boolean only — never decrypted credentials or API keys.

---

## 3. Database & API Contracts (Defined Before Parallel Implementation)

### 3.1 Database Contract (`0013_cp06_workspace_settings`)

1. **`tenant_settings`** (one row per tenant; `GET` is read-only and does not create a row; `PATCH` atomically creates the row from defaults if absent, then applies the requested changes):
   - `id` (`tset_...`, PK), `tenant_id` (`FK -> tenants(id) ON DELETE RESTRICT`, `UniqueConstraint("tenant_id")`).
   - `workspace_display_name` (`String(120)`, nullable).
   - `default_locale` (`String(16)`, `default="fa-IR"`, `CheckConstraint` on allowed locales `('fa-IR', 'en-US')`).
   - `default_tone` (`String(32)`, `default="professional"`).
   - `default_site_id` (`String(64)`, nullable, composite FK `(default_site_id, tenant_id) -> sites (id, tenant_id) ON DELETE SET NULL (default_site_id)` so deleting a `Site` nulls only `default_site_id` and preserves `tenant_id`).
   - `created_at`, `updated_at` (`TimestampMixin`).
   - `ENABLE` + `FORCE ROW LEVEL SECURITY` (`FOR ALL` under `icpe_app_runtime`, `NOBYPASSRLS`).
   - **Virtual GET defaults when no row exists:** `workspace_display_name=null`, `default_locale="fa-IR"`, `default_tone="professional"`, `default_site_id=null`; quota fields are read from the existing tenant quota source. This response is computed without `INSERT`, `UPDATE`, or other database mutation. The first `PATCH` performs an atomic insert-or-update under the tenant context.
2. **Read-Only Analytics Indexes (if query plans require):**
   - Composite indexes on `(tenant_id, created_at)` for `ai_usage_logs`, `articles`, and `wordpress_sync_jobs` (non-breaking, additive only).

### 3.2 API Contract (`/api/v1`)

| Method & Path | Roles | Purpose & Contract |
| --- | --- | --- |
| `GET /api/v1/reports/overview` | `ALL_ROLES` | Returns `OverviewReportRead`: `kpis` (projects by stage, articles generated/approved, WP drafts synced/attention, media bytes used/quota), `recent_projects` (top 5), `recent_activity` (top 10 audit/job events), `service_health` (PostgreSQL, Redis, MinIO, AI providers configured count). |
| `GET /api/v1/reports/production` | `ALL_ROLES` | Query params: `date_from`, `date_to`, `site_id?`. Returns `ProductionReportRead`: `throughput_series` (daily briefs/articles/WP drafts) and `wp_delivery_summary`. Must not expose AI spend, provider cost, or sensitive token-cost breakdowns. |
| `GET /api/v1/reports/search` | `ALL_ROLES` | Query params: `date_from`, `date_to`, `site_id?`, `limit` (`<= 100`). Returns `SearchReportRead`: `totals` (clicks, impressions, avg CTR, avg position), `daily_series`, `top_pages`, `top_queries`. |
| `GET /api/v1/reports/ai-costs` | `ADMIN_ROLES` (`owner`, `admin`) | Query params: `date_from`, `date_to`, `site_id?`. Returns AI spend, tokens, cost by capability/provider, and error/fallback rates. |
| `GET /api/v1/reports/export` | Role depends on `report_type` | Query params: `report_type` (`production \| search \| ai_cost`), `format` (`csv \| json`), `date_from`, `date_to`, `site_id?`. `production` and `search` exports are `ALL_ROLES`; `ai_cost` export is `ADMIN_ROLES` only. Streams sanitized CSV or JSON attachment (`Content-Disposition: attachment`). |
| `GET /api/v1/tenants/settings` | `ALL_ROLES` | Returns `TenantSettingsRead` (`workspace_display_name`, `default_locale`, `default_tone`, `default_site_id`, `media_quota_bytes`, `media_quota_count`). |
| `PATCH /api/v1/tenants/settings` | `ADMIN_ROLES` (`owner`, `admin`) | Updates `workspace_display_name`, `default_locale`, `default_tone`, `default_site_id` (validates `default_site_id` belongs to tenant). |

---

## 4. PR & Task Decomposition

| PR | Task ID | Owner | Scope | Dependencies | Risk | Acceptance Criteria | Test Plan | Expected Deliverables |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **1** | `CP06-PR1` | Backend Architect | Migration `0013_cp06_workspace_settings`, `TenantSettings` ORM + `FORCE RLS`, frozen Pydantic schemas (`reports.py`, `tenant_settings.py`) & TypeScript API types (`src/types/reports.ts`, `settings.ts`) | `CP-05` | Low | `alembic upgrade/downgrade` clean; `FORCE RLS` verified; schema contracts frozen for parallel PRs | Alembic cycle test, RLS isolation test on `tenant_settings`, Ruff + Mypy | **Implemented** (`feat/cp-06-pr1-contract-freeze`) |
| **2** | `CP06-PR2` | Backend Engineer | `ReportsService` + `/api/v1/reports/*` (`overview`, `production`, `search`, `ai-costs`, `export`) with bounded date ranges, `get_tenant_db()`, split report RBAC, and hardened CSV formula neutralization | `CP06-PR1` | Med | All report endpoints return accurate tenant-scoped aggregates; AI cost data and its export are restricted to `owner`/`admin`; untrusted text is formula-safe without coercing typed negative numbers; no cross-tenant leakage | `pytest` against `icpe_test` (RLS cross-tenant, date bounds, CSV formula injection after whitespace/control prefixes, tab/CR/LF prefixes, numeric negative preservation, RBAC for AI-cost endpoint/export, empty tenant), Ruff + Mypy | `services/reports_service.py`, `api/v1/reports.py`, backend tests |
| **3** | `CP06-PR3` | Backend Engineer | `TenantSettingsService` + `GET/PATCH /api/v1/tenants/settings` (`ALL_ROLES` read with virtual defaults and no DB write, `ADMIN_ROLES` write with atomic create-on-PATCH, `default_site_id` tenant check) | `CP06-PR1` | Low | `GET` for a tenant without a settings row returns documented defaults and creates no row; concurrent first `PATCH` calls create exactly one row; `editor`/`viewer` get `403` on `PATCH`; cross-tenant `default_site_id` rejected `404/422`; `Site` delete nulls `default_site_id` | `pytest` read-only GET/no-row-write, defaults, concurrent upsert, RBAC, cross-tenant `site_id`, and `ON DELETE SET NULL` tests, Ruff + Mypy | `services/tenant_settings_service.py`, `api/v1/tenants.py` extension, tests |
| **4** | `CP06-PR4` | Frontend Engineer | Live `/` (`OverviewPage.tsx`) + `/reports` (`src/routes/reports.tsx` + `src/features/reports/`) wired to `/api/v1/reports/*` with Persian RTL charts/tables, date/site filters, CSV/JSON download, AI-cost views only for `owner`/`admin`, and `DemoBadge` fallback only when `isDemoModeAllowed()` | `CP06-PR1` (contract) | Med | Authenticated `/` shows live KPIs (no static placeholder); `/reports` supports production + search tabs and export; AI-cost tab/export is hidden and inaccessible to `editor`/`viewer`; RTL spacing (`ps/pe`) | Vitest component/mocked-API tests, ESLint, `tsc --noEmit`, `vite build` | `src/features/reports/*`, updated `OverviewPage.tsx` & `reports.tsx`, tests |
| **5** | `CP06-PR5` | Frontend Engineer | `/settings` (`src/routes/settings.tsx` + `src/features/settings/`) for Workspace Profile/Defaults (`PATCH /tenants/settings`), Team Members & Roles (`/tenants/members`), Invitations (`/tenants/invitations`), and Media Quota readout | `CP06-PR1`, `CP06-PR3`, `CP06-PR4` | Low–Med | `owner`/`admin` can update workspace defaults and manage members/roles/invites; non-admin redirected/blocked cleanly; full cross-stack smoke check | Vitest component tests, RBAC guard tests, ESLint, `tsc --noEmit`, `vite build` | `src/features/settings/*`, updated `settings.tsx`, tests |

---

## 5. Parallelization Plan

```mermaid
flowchart LR
  W1["Wave 1 (Contract Freeze): CP06-PR1"] --> W2A["Wave 2a (BE): CP06-PR2 (/reports)"]
  W1 --> W2B["Wave 2b (BE): CP06-PR3 (/tenants/settings)"]
  W1 --> W2C["Wave 2c (FE): CP06-PR4 (/ & /reports UI)"]
  W2A --> W3["Wave 3 (Integration): CP06-PR5 (/settings UI & E2E verification)"]
  W2B --> W3
  W2C --> W3
```

- **Wave 1 (`CP06-PR1`):** Must merge first so the database schema, Pydantic response models, and TypeScript contract types are frozen.
- **Wave 2 (`CP06-PR2`, `CP06-PR3`, `CP06-PR4`):** Can safely execute **in parallel** on separate branches/worktrees because `CP06-PR2` (`/reports/*`) and `CP06-PR3` (`/tenants/settings`) touch disjoint backend modules, while `CP06-PR4` builds the frontend against the frozen `CP06-PR1` contract.
- **Wave 3 (`CP06-PR5`):** Integrates `/settings` UI after `CP06-PR3` lands and verifies end-to-end compatibility across `/`, `/reports`, and `/settings`.


## 6. Final Delivery & Verification Record (2026-12-08)

### 6.1 Merged Delivery

| Work item | PR | Merge commit | Delivered scope |
| --- | --- | --- | --- |
| CP06-PR1 | [#44](https://github.com/seoprime90/intelligent-content-studio/pull/44) | `29cde239fe33a46c1396aea77e074604899c8a93` | Migration `0013_cp06_workspace_settings`, `TenantSettings` ORM and `FORCE RLS`, frozen Pydantic and TypeScript contracts |
| CP06-PR3 | [#45](https://github.com/seoprime90/intelligent-content-studio/pull/45) | `ada41a1ca7293dad9d3d13ffb55a3d33f72cc6a3` | Tenant settings GET/PATCH service and API; read-only virtual defaults and atomic upsert |
| CP06-PR2 | [#46](https://github.com/seoprime90/intelligent-content-studio/pull/46) | `e4456bf3539e8126bc463d6b3bff2c5e9929e2b7` | Operational reporting API, tenant-scoped aggregates, role-split AI-cost access, hardened CSV/JSON export |
| CP06-PR4 | [#47](https://github.com/seoprime90/intelligent-content-studio/pull/47) | `362de137e4cc0c6ca3507573a82688fd69133475` | Live Overview and Reports UI, filters, exports, AI-cost RBAC |
| CP06-PR5 | [#48](https://github.com/seoprime90/intelligent-content-studio/pull/48) | `0f408601f052bbe47bd4bfa10853df6ae4c48157` | Workspace settings, team administration, invitations, media quota UI |
| DEF-CP06-01 | [#49](https://github.com/seoprime90/intelligent-content-studio/pull/49) | `1f9a8b58f57c038583ea47716800570a3f0589ae` | Demo mode is restricted to explicitly unauthenticated development sessions; loading, service-unavailable, missing auth context, and authenticated sessions never fall through to demo data |

### 6.2 DEF-CP06-01 Final Behavior

- Authenticated sessions use the live API in both development and production.
- Demo preview is available only when the environment permits it and auth status is explicitly `unauthenticated`.
- `loading`, `service_unavailable`, and missing `AuthContext` do not activate demo mode.
- Authenticated API failures surface errors and do not fall back to synthetic demo data.
- Overview, Reports, and Settings share the same demo policy; report RBAC remains enforced.

### 6.3 Verification Evidence

For PR #49 head `56014ba119ec751af5c99804820c08bb5690ead1`:

- Local frontend typecheck passed: `npx tsc --noEmit`.
- Local lint passed with zero errors (11 pre-existing warnings in unrelated files).
- Local tests passed: 20 test files, 129 tests, zero failures.
- Local production build passed (Vite + Nitro).
- GitHub Actions `ICPE CI` run [48126597690](https://github.com/seoprime90/intelligent-content-studio/actions/runs/48126597690) passed both Backend and Frontend jobs.
- PR #49 was squash-merged to `main` as `1f9a8b58f57c038583ea47716800570a3f0589ae`.
- A separate post-merge `push` workflow run for the merge commit was not returned by GitHub when this record was prepared; PR checks are not represented as a separately observed post-merge run.

### 6.4 Completion Boundary

CP-06 and DEF-CP06-01 are complete and merged. This record does not claim implementation of CP-07 or AUTH-08; those remain separate roadmap items and require their own scope and readiness decisions.
