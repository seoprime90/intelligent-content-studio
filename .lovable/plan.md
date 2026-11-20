# UI-02 — Keyword Intelligence: Inventory, Keywords, Intent, Clusters

Frontend-only, demo data. Preserves the `/keywords` layout, `SiteProvider`/`SiteSelector`, `siteId`+`tenantId` conventions, `DemoBadge` labelling, Persian RTL, and the FastAPI boundary. No persistence, fetch, storage, auth or integrations.

## 1. Route tree and navigation

```text
src/routes/
  keywords.tsx              layout (unchanged: SiteProvider + subnav + Outlet)
  keywords.index.tsx        /keywords            dashboard (UI-01)
  keywords.sites.tsx        /keywords/sites      sites (UI-01)
  keywords.inventory.tsx    /keywords/inventory  NEW
  keywords.database.tsx     /keywords/database   NEW  (keyword table)
  keywords.intent.tsx       /keywords/intent     NEW
  keywords.clusters.tsx     /keywords/clusters   NEW
```

- `KEYWORD_SUBNAV` in `src/config/navigation.ts` grows to 6 items (dashboard, sites, inventory, keywords, intent, clusters); its `to` union widens accordingly. The existing tab bar in `KeywordsLayout` renders them with horizontal scroll on mobile (already `overflow-x-auto`).
- Sidebar keeps one "Keyword Intelligence" entry; `findNavItem` prefix match already highlights it for sub-routes.
- Row detail uses a side `Sheet` (drawer) rather than detail routes, avoiding new `$id` routes. Open row id held in component state (not URL) to keep scope small.
- Each new route has its own unique `head()` (title, description, og:*, twitter:card).
- Filters/sort/page are local component state (not URL search params) — simpler, resets on site change by design. Risk noted below.

## 2. Shared building blocks (`src/features/keywords/shared/`)

- `KiPageHeader` — PageHeader + `SiteSelector` + `DemoBadge` (pattern already used by dashboard).
- `DataTableToolbar` — search input, filter Selects, "clear filters", result count.
- `SortableHeader` — column header button with aria-sort.
- `TablePagination` — wraps shadcn `pagination`, page size 10/25/50, Persian digits.
- `useTableState<T>(rows, config)` — pure filter→sort→paginate hook; logic lives in a pure `tableQuery.ts` so it is unit-testable.
- `NoSiteState` / `NoDataState` — EmptyState wrappers for "no active site" and "site has no demo data" (e.g. `site-new`).
- `IntentBadge`, `ConfidenceMeter`, `OpportunityScore`, `UnavailableValue` ("نامشخص — منبع داده‌ای ندارد" with tooltip).

## 3. Pages

### 3.1 Content Inventory (`/keywords/inventory`) — `InventoryPage`
- Table: title, URL slug (LTR), type (post/page), WP status (publish/draft/pending/private), category, primary keyword (or "—"), GSC clicks, last modified.
- Search by title/slug; filters: type, status, category (options derived from the site's rows); sort by title, clicks, modified; pagination.
- Row click → `Sheet` with metadata, assigned keywords (links to keyword table filtered? — no: just a list, to avoid cross-page state), Rank Math focus keyword (demo), "source: demo WordPress snapshot".
- Selection: row checkboxes + "select all on page"; a sticky **scope indicator** bar: "۱۲ مورد از ۸۴ انتخاب شده — دامنه تحلیل" with clear button. Selection is local and labelled demo-only; no action buttons beyond clear (analysis actions are UI-03+).

### 3.2 Keyword Database (`/keywords/database`) — `KeywordDatabasePage`
- Columns: keyword, association (primary/secondary/unassigned) + linked page, intent, cluster, clicks, impressions, CTR %, avg position, opportunity score (0–100), status (tracked/new/ignored), search volume.
- **Search volume** column always renders `UnavailableValue` because the source is GSC; header tooltip explains GSC does not provide volume. Type field is `searchVolume: { value: number; source: string } | null` and all mocks are `null`.
- Filters: search text, intent, cluster, association, status, position band (1–3, 4–10, 11–20, 20+); sort on all numeric columns; pagination.
- Row → Sheet with metrics, linked page, cluster, "opportunity score is a demo heuristic" note.
- Status change (track/ignore) in-row via dropdown — local state.

### 3.3 Search Intent (`/keywords/intent`) — `IntentPage`
- Summary strip: counts per intent and per review state (suggested / approved / overridden).
- List/table of classifications: target (keyword or page), suggested intent, confidence, review state.
- Filters: intent, review state, confidence band, target type.
- Detail Sheet: explanation text + evidence bullets (e.g. SERP-feature hints, modifiers) labelled "توضیح نمایشی — تولید‌شده توسط AI نیست".
- Actions: **Approve**, **Override** (pick other intent + optional note, required reason), **Reset to suggestion**. Bulk approve for selected rows. Overridden rows show original vs. final intent. All actions toast "فقط در حالت نمایشی ذخیره شد".

### 3.4 Topic Clustering (`/keywords/clusters`) — `ClustersPage`
- Card grid or table of clusters: name, primary topic, keyword count, intent mix (stacked mini bar), confidence, status (suggested/approved/rejected), version badge "v3".
- Detail Sheet: keyword list in cluster, edit name/primary topic, status change.
- Interactions (all through a reducer):
  - **Move keyword** to another cluster (select in row).
  - **Merge** 2+ selected clusters → dialog for resulting name.
  - **Split**: choose keywords from a cluster → new cluster.
  - **Create** empty cluster; **Edit** name/primary topic; approve/reject.
- **History panel**: each reducer action appends `{version, action, at, summary}`; shows list + version number; "Undo last" (feasible because reducer keeps snapshots). Labelled demo-only.
- Guard rails: cannot merge <2, cannot split all keywords out, cluster with 0 keywords shows warning, primary keyword invariant (keyword belongs to exactly one cluster).

## 4. Domain types (`src/types/domain.ts`, appended)

```ts
type ContentType = "post" | "page";
type WpStatus = "publish" | "draft" | "pending" | "private";
interface ContentItem { id; siteId; tenantId; title; slug; type; wpStatus; category; modifiedAt; gscClicks: number|null; primaryKeywordId: string|null; focusKeyword: string|null }

type SearchIntent = "informational" | "commercial" | "transactional" | "navigational";
type KeywordAssociation = "primary" | "secondary" | "unassigned";
interface KeywordRecord { id; siteId; tenantId; keyword; association; contentId: string|null; intent: SearchIntent|null; clusterId: string|null;
  gsc: { clicks; impressions; ctr; position } | null; opportunityScore: number; status: "tracked"|"new"|"ignored";
  searchVolume: { value: number; source: string } | null }

type ReviewState = "suggested" | "approved" | "overridden";
interface IntentClassification { id; siteId; tenantId; targetType: "keyword"|"content"; targetId; suggested: SearchIntent; confidence: number /*0–1*/;
  explanation: string; evidence: string[]; review: ReviewState; finalIntent: SearchIntent; overrideNote?: string }

type ClusterStatus = "suggested" | "approved" | "rejected";
interface TopicCluster { id; siteId; tenantId; name; primaryTopic; keywordIds: string[]; confidence; status: ClusterStatus }
interface ClusterHistoryEntry { version: number; siteId; tenantId; action: "create"|"edit"|"move"|"merge"|"split"|"status"; summary: string; at: string }
```
Derived values (keyword count, intent mix) are computed, not stored.

## 5. Mock data (`src/mocks/keywordIntelligence.ts`)

- `DEMO_KI_DATA: Record<SiteId, { inventory; keywords; intents; clusters }>` keyed like `DEMO_SITE_DASHBOARDS`.
- `site-shop`: ~60 content items, ~80 keywords, ~8 clusters (enough for pagination); `site-blog`: ~25/~35/~4; `site-old`: small set; `site-new`: no entry → empty state.
- Generated deterministically (seeded helper, no `Math.random`) with Persian titles, `.example` domains, IDs prefixed by site (`shop-kw-001`) so cross-site leakage is detectable in tests.
- Referential integrity: every keyword `clusterId` exists in the same site; every cluster `keywordIds` subset of that site's keywords; `contentId` in same site.
- No volume values anywhere.

## 6. State and site isolation

- New `KiDataProvider` mounted inside `SiteProvider` in `KeywordsLayout` (layout file gets one wrapper; no route changes). Holds a `useReducer` store **keyed by siteId**: `Record<SiteId, SiteWorkspaceState>` lazily initialised from mocks on first access — edits on site A survive switching to B and back during the session, never mix.
- Hooks: `useSiteInventory()`, `useSiteKeywords()`, `useSiteIntents()`, `useSiteClusters()` — each reads `activeSiteId` and returns only that slice, plus a final `filter(r => r.siteId === activeSiteId)` guard (same defensive pattern as `getSiteDashboard`).
- Reducers are pure functions in `kiReducers.ts` (cluster ops, intent review, keyword status) — unit tested without React.
- Per-page UI state (filters, sort, page, selection, open drawer) is reset on site change via `key={activeSiteId}` on the page body, so no stale selection/drawer from another site.
- No localStorage, URL persistence, fetch, or server functions. Reload restores mock state (documented).
- Disclaimer text kept: site selection is UI state, not access control.

## 7. Acceptance criteria

Navigation
- AC-NAV-1 KI tab bar shows 6 items; each route renders with active tab highlighted and sidebar KI item active.
- AC-NAV-2 Every new route has unique head metadata.
- AC-NAV-3 No links to UI-03+ features.

Isolation
- AC-ISO-1 Switching SiteSelector updates data on all four pages; no record from another site is shown.
- AC-ISO-2 Every mock record has siteId and tenantId; IDs unique.
- AC-ISO-3 Edits made on site A are not visible on site B; returning to A shows A's edits (session only).
- AC-ISO-4 Filters, selection and open drawer reset on site change.
- AC-ISO-5 `site-new` and "no active site" show empty states on all four pages.

Inventory
- AC-INV-1 Search by title/slug, filter by type/status/category combine (AND).
- AC-INV-2 Sort by title/clicks/modified asc/desc; pagination with page size options; count reflects filters.
- AC-INV-3 Row opens drawer with details. AC-INV-4 Selection scope indicator shows selected/total and clears.

Keywords
- AC-KW-1 Columns as specified; filters and sorting work. AC-KW-2 Search volume never shows a number; shows "unavailable" with source explanation. AC-KW-3 Status change updates the row and the filter counts.

Intent
- AC-INT-1 Four intents with confidence and explanation/evidence. AC-INT-2 Approve sets state; Override requires a different intent and stores note; Reset restores suggestion. AC-INT-3 Bulk approve affects only selected rows of the active site. AC-INT-4 Demo-only label visible.

Clusters
- AC-CL-1 Cards show count, primary topic, intent mix, confidence, status, version.
- AC-CL-2 Move keyword keeps each keyword in exactly one cluster; counts update.
- AC-CL-3 Merge (≥2) and split (≥1, not all) produce valid clusters; create/edit work.
- AC-CL-4 Each action increments version and adds history entry; undo restores previous state.

General
- AC-GEN-1 DemoBadge on every page; RTL logical spacing; usable at 390px (tables scroll horizontally).
- AC-GEN-2 No fetch/storage/DB/auth/server code added; no dependencies added.
- AC-GEN-3 Tests, typecheck, lint (0 errors), production build pass.

## 8. Test plan

Vitest unit (new `src/test/keyword-ui02.test.ts`, `src/test/cluster-reducer.test.ts`):
- mock integrity: ids unique, siteId/tenantId present, referential integrity per site, no `searchVolume` values (AC-ISO-2, AC-KW-2).
- selectors return only active-site records (AC-ISO-1).
- `tableQuery`: filter AND, sort both directions, pagination bounds (AC-INV-1/2).
- intent reducer: approve/override/reset/bulk scoped to site (AC-INT-2/3).
- cluster reducer: move/merge/split invariants, version + history, undo (AC-CL-2/3/4).
- site-keyed store: edit on A not on B (AC-ISO-3).
- update `navigation.test.ts` for 6 subnav entries; `app-routing.test.tsx` that the 4 routes render.
Browser (Playwright, 1280 and 390): visit each page, switch site, confirm data changes and drawers close; perform one override and one merge; screenshot.
Commands: `bunx vitest run`, `bunx tsgo -b --noEmit`, `bunx eslint src`, `bunx vite build`.

## 9. Scope exclusions
Opportunity analysis, topic relationship graph, content recommendation transfer, link management, keyword import/export, real WordPress/Rank Math/GSC calls, AI calls, persistence, URL-synced filters, auth/permissions, dark mode, publishing.

## 10. Risks
- Tables wide in RTL on mobile → horizontal scroll container, sticky first column.
- Mock volume: ~200 generated rows; keep generator deterministic to avoid SSR hydration mismatch.
- Cluster ops complexity → keep in pure reducer with tests before UI.
- Local filter state not shareable via URL (accepted; could move to search params later).
- Users could read "approved" as real → persistent demo labels and toasts.
- `KeywordsLayout` gains a provider; dashboard keeps reading its own mocks (dashboard KPI counts won't match UI-02 mock counts — label as independent demo sets or align counts; recommend aligning `keywords`/`clusters` KPI numbers is out of scope, noted).

## 11. Implementation order
1. Types + deterministic mocks + integrity tests.
2. Pure `tableQuery`, intent and cluster reducers + tests.
3. `KiDataProvider` (site-keyed) + hooks; wire into `KeywordsLayout`; isolation tests.
4. Subnav entries + 4 route files with head().
5. Shared table toolbar/pagination/sort/empty-state components.
6. Inventory page → Keyword Database → Intent → Clusters (with history/undo).
7. Docs update (`frontend-foundation.md` UI-02 section, AGENTS.md rule only if a new structural decision).
8. Full checks + Playwright at both widths; fix UI-02 defects only.
