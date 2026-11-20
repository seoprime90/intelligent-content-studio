# ICPE Frontend Foundation (Phase M0 + M1 UI)

## Status

UI scaffolding only. **No backend, database, authentication, AI calls, integrations,
workflows or publishing are implemented.** All metrics/lists are demo data from `src/mocks/`
and are labelled "داده نمایشی" (Demo data) in the UI.

## Stack

- TanStack Start v1 (React 19, TypeScript, Vite 7), file routes in `src/routes/`.
- Tailwind CSS v4; design tokens (oklch) in `src/styles.css`. Light theme only.
- Persian (`fa`) RTL by default (`<html lang="fa" dir="rtl">`). Font stack: Vazirmatn
  (optional Google Fonts link) → Tahoma → system fonts, so the UI works if font loading fails.
- shadcn/ui primitives in `src/components/ui/`.

## Structure

- `src/components/layout/` — app shell, sidebar (drawer on < lg), top bar.
- `src/components/common/` — DemoBadge, StatusBadge, SectionCard, PageHeader, EmptyState, PlaceholderPage.
- `src/features/<feature>/` — feature modules (currently `overview`).
- `src/config/` — navigation and lifecycle-stage definitions.
- `src/types/domain.ts` — view-model types; every entity has `tenantId`.
- `src/mocks/` — typed demo data, never imported by shared UI primitives.

## Backend boundary (planned)

- External **Python 3.13+ FastAPI** service owns all business logic, authentication and authorisation.
- External **PostgreSQL**, tenant-aware from day one (V1 UX shows a single workspace).
- Frontend will call FastAPI over HTTP; no secrets or service credentials in the frontend.
- Auth will be designed with FastAPI; the UI never trusts client-side state for access decisions.

## Planned services (all "Not connected"/"Planned")

FastAPI, PostgreSQL, WordPress, Rank Math, Google Search Console, MinIO, Redis,
LangGraph (orchestration), n8n (automation, hybrid), 9Router (model gateway).

## Not done yet

API client layer, auth, real data fetching, i18n framework, dark mode, per-module UIs.

## UI-01 — Keyword Intelligence: multi-site context, dashboard, site management

- Routes: `/keywords` (layout `keywords.tsx` + dashboard `keywords.index.tsx`), `/keywords/sites`.
- `SiteProvider` (`src/features/keywords/SiteContext.tsx`) wraps every `/keywords/*` route so future
  module pages reuse the same active site; `SiteSelector` is the shared picker.
- Types `Site`, `SiteDashboardData` etc. in `src/types/domain.ts` carry `siteId` and `tenantId`.
- Demo data: `src/mocks/keywordSites.ts`, keyed by `siteId`, fictional `.example` domains.
- Site add/edit/activate and "manual sync" are in-memory demo state only: no persistence,
  credentials, API calls or real connections. KPI cards open a detail dialog (no UI-02+ pages).
- **Site selection is frontend demo state, not security enforcement.** Real tenant and site
  isolation must be enforced by FastAPI and PostgreSQL in the future.

## UI-02 — Keyword Intelligence: inventory, keywords, intent, clusters

- Routes: `/keywords/inventory`, `/keywords/database`, `/keywords/intent`, `/keywords/clusters`, all inside
  the `/keywords` layout and listed in `KEYWORD_SUBNAV`.
- Code: `src/features/keywords/ki/`. `KiDataProvider` (inside `SiteProvider`) holds a reducer store keyed by
  `siteId`; `selectWorkspace` returns only the active site's records. Pure logic: `kiReducers.ts`, `tableQuery.ts`.
- Demo data: `src/mocks/keywordIntelligence.ts`, deterministic, site-prefixed ids. `site-new` has no data.
- Search volume is always `null` and shown as "unknown": GSC does not provide volume.
- Intent review, keyword status and cluster create/edit/move/merge/split/undo are in-memory demo state only;
  they reset on reload. No WordPress, GSC, AI or backend calls. Not a security boundary.
