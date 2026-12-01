---
name: icpe-architecture
description: >-
  Guides architectural decisions, layer boundaries, and cross-stack changes in the
  Intelligent Content Production Engine (ICPE). Use when designing new features,
  modifying frontend-backend contracts, checking multi-tenant boundaries, or
  navigating between TanStack Start (`src/`) and FastAPI (`backend/src/icpe/`).
---

# ICPE Architecture

## Scope & Responsibilities
- Owns system boundaries between the Persian RTL frontend (`src/`), the FastAPI backend (`backend/src/icpe/`), PostgreSQL 17 (`icpe_dev`), Redis 7, and external integrations (WordPress, Rank Math, GSC, AI providers).
- Governs domain event emission (`backend/src/icpe/events/`) and Live vs. Demo mode switching (`src/lib/api/icpeClient.ts`, `src/features/keywords/SiteContext.tsx`).

## When to Use
- Before adding a new route, API resource, database entity, or external integration.
- When resolving whether state belongs in PostgreSQL, FastAPI, TanStack Query, or `KiDataProvider`.

## Engineering Standards
- Keep business logic, authentication, credential encryption, and persistence strictly in `backend/src/icpe/`.
- Mirror backend DTOs explicitly in `src/lib/api/icpeClient.ts` and `src/types/domain.ts` (every domain type includes `tenantId`).
- UI defaults to Persian RTL using Tailwind logical spacing (`ps`/`pe`/`ms`/`me`) and registers routes via `src/config/navigation.ts`.
- Never allow Demo fallback (`src/mocks/`) to masquerade as live data; surface `DemoBadge` whenever `/api/v1/health` is unreachable or `database !== "ok"`.

## Implementation Procedures
1. Review existing ADRs in `docs/adr/` (`ADR-001` through `ADR-004`) and architecture docs in `docs/architecture/`.
2. Define schema + Alembic revision (`backend/alembic/versions/`), repository (`backend/src/icpe/repositories/`), and service (`backend/src/icpe/services/`).
3. Expose typed FastAPI endpoints under `backend/src/icpe/api/v1/` and update `src/lib/api/icpeClient.ts`.
4. Build feature UI in `src/features/<name>/` and route module in `src/routes/`.

## Testing Requirements
- Backend contract & tenant isolation: `cd backend && uv run pytest`.
- Frontend unit & routing tests: `npm test` (Vitest) and `npm run build` (TanStack Start + Vite).
- Browser E2E verification via Playwright against local dev servers (`localhost:3000` + `localhost:8000`).

## Security Constraints
- Zero secrets or API keys in `src/` or `VITE_*` variables.
- Resolve `tenant_id` server-side via `get_tenant_context` (`backend/src/icpe/api/deps.py` / `security/auth.py`), never from client request bodies.

## References
- [docs/architecture/seo-intelligence-architecture.md](../../../docs/architecture/seo-intelligence-architecture.md)
- [docs/architecture/frontend-foundation.md](../../../docs/architecture/frontend-foundation.md)
- [docs/architecture/multi-provider-ai.md](../../../docs/architecture/multi-provider-ai.md)
- [docs/adr/](../../../docs/adr/)
