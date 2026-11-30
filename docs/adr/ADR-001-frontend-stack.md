# ADR-001: Retain TanStack Start Frontend Instead of Migrating to Next.js

- **Status:** Accepted
- **Date:** 2026-11-30
- **Context:** An earlier high-level blueprint referenced Next.js for the ICPE frontend, whereas the active repository uses TanStack Start (`@tanstack/react-start` + `@tanstack/react-router` + React 19 + TypeScript + Tailwind CSS v4 + shadcn/ui), connected to Lovable (`tanstack_start_ts_current`).
- **Investigation Findings:**
  1. `README.md` and `.lovable/project.json` explicitly specify TanStack Start and state *"do not migrate to Next.js"*.
  2. The repository already contains a production-grade Persian RTL shell, 10 navigation sections, Overview dashboard, and 6 Keyword Intelligence routes (`/keywords`, `/keywords/sites`, `/keywords/inventory`, `/keywords/database`, `/keywords/intent`, `/keywords/clusters`) with unit-tested state management (`kiReducers.ts`, `tableQuery.ts`) and typed domain contracts (`src/types/domain.ts`).
  3. Migrating to Next.js would break Lovable bidirectional synchronization, discard existing UI-01/UI-02 work, and add zero functional capability to the SEO Intelligence Engine.
- **Decision:** Keep **TanStack Start + React + TypeScript** as the frontend framework and connect it cleanly to the external **Python 3.13+ FastAPI** backend via REST + TanStack Query.
- **Consequences:** All frontend enhancements remain compatible with Lovable sync, existing RTL design tokens, and existing Vitest unit tests.
