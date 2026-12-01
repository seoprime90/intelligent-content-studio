# ADR-002: External FastAPI Backend, PostgreSQL Multi-Tenancy, and Credential Isolation

- **Status:** Accepted
- **Date:** 2026-11-30
- **Context:** `AGENTS.md` and `README.md` require business logic, authentication, and persistence to live in an external Python 3.13+ FastAPI service backed by PostgreSQL, while keeping Lovable-managed directories (`supabase/migrations/`, `drizzle/`) untouched.
- **Decision:**
  1. Place the Python backend in `backend/` with `uv` + `pyproject.toml`, Alembic migrations in `backend/alembic/`, and strict separation of concerns (`api` -> `services` -> `repositories` -> `db/models`, plus `integrations/`).
  2. Enforce `tenant_id` on every domain table and `site_id` on every site-owned table. Repository queries require an authenticated `TenantContext` derived server-side (JWT in production, configurable `X-Tenant-Id` only in explicit local `dev_header` mode).
  3. Store integration credentials encrypted with Fernet (`ICPE_CREDENTIAL_ENCRYPTION_KEY`) in `site_integrations.encrypted_credentials` and never serialize plaintext credentials in API responses, OpenAPI examples, or logs.
- **Consequences:** All tenant and site isolation is enforced at the FastAPI + PostgreSQL layer; frontend `SiteProvider` remains purely UI state.
