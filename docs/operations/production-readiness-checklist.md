# ICPE Production Readiness & Operations Checklist

This document defines the mandatory security, configuration, database, CI, and recovery checks required before deploying ICPE outside local development.

---

## 1. GitHub Actions CI Secrets & Variables

- Workflow file: [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)
- **Required GitHub Repository Secrets:** **None.** CI runs strictly with ephemeral test-only configuration against isolated `postgres:17-alpine` and `redis:7-alpine` service containers and `respx`-mocked external APIs.
- **Required GitHub Repository Variables:** **None.**
- External credentials (`WP_TEST_*`, `JEV_API_KEY`, `NINE_ROUTER_*`, `GSC_*`) must **never** be added to CI logs or PR workflows.

---

## 2. Production Authentication & Encryption Configuration

| Setting | Required Production Value | Notes |
| --- | --- | --- |
| `ICPE_ENV` | `production` | Disables local `localhost`/`127.0.0.1` wildcard CORS regex in `icpe.main`. |
| `ICPE_AUTH_MODE` | `bearer_jwt` | Rejects `X-Tenant-Id` / `X-Dev-User` development headers; requires signed Bearer JWT with `tenant_id` / `sub` claims. |
| `ICPE_JWT_SECRET` | `>= 32` random high-entropy bytes | Generated independently per environment; never reuse default `dev-only-*` strings. |
| `ICPE_CREDENTIAL_ENCRYPTION_KEY` | Valid 32-byte URL-safe base64 Fernet key | Generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Required explicitly so encrypted `site_integrations` and `ai_providers` credentials are never tied to fallback derivation. |
| `ICPE_CORS_ORIGINS` | Explicit HTTPS origin allowlist | Set only the production frontend origin(s), never `*`. |
| `VITE_ICPE_API_URL` | Public HTTPS API URL (`/api/v1`) | Contains no secrets; safe for browser bundle. |

---

## 3. Secret Management

- Store all production secrets (`ICPE_JWT_SECRET`, `ICPE_CREDENTIAL_ENCRYPTION_KEY`, `DATABASE_URL`, `REDIS_URL`, `JEV_API_KEY`, `NINE_ROUTER_API_KEY`, per-site WordPress App Passwords, GSC Service Account JSON) in a dedicated Secret Manager / encrypted runtime environment — **never** in Git, `.env.example`, or frontend code.
- WordPress integration accounts should use a dedicated **Read-Only / Editor** WordPress Application Password unless explicit publishing workflows are enabled in a later phase.
- Google Search Console Service Accounts must be granted **Restricted (read-only)** access on the target property with OAuth scope `https://www.googleapis.com/auth/webmasters.readonly` only.
- Key rotation plan:
  - Rotating `ICPE_JWT_SECRET` invalidates active sessions (plan brief re-authentication window).
  - Rotating `ICPE_CREDENTIAL_ENCRYPTION_KEY` requires re-encrypting `site_integrations.encrypted_credentials` and `ai_providers.encrypted_credentials` using `MultiFernet` or a controlled re-encryption script before removing the old key.

---

## 4. Database Backup & Restore (PostgreSQL 17)

- **Automated Pre-Deploy & Daily Backups:**
  ```bash
  pg_dump --format=custom --no-owner --no-acl "$DATABASE_URL_PLAIN" -f "icpe_backup_$(date -u +%Y%m%dT%H%M%SZ).dump"
  ```
- **Verify Backup Integrity Regularly (Restore Drill to Isolated Staging DB):**
  ```bash
  createdb icpe_restore_verify
  pg_restore --no-owner --no-acl -d icpe_restore_verify icpe_backup_<timestamp>.dump
  ```
- Confirm `tenants`, `sites`, `site_integrations`, `content_pages`, `keywords`, `page_keywords`, `keyword_metrics`, `ai_providers`, and `domain_events` counts match source snapshots, and verify RLS remains enabled on all tenant tables (`SELECT tablename, rowsecurity FROM pg_tables WHERE schemaname = 'public';`).

---

## 5. Migration & Rollback Strategy

- **Forward Migration Order (`backend/alembic/versions/`):**
  1. `bf72f4fa173c` — `initial_seo_intelligence`
  2. `870875bbbf4b` — `multi_provider_ai`
  3. `0003_rls_and_mcp` — `Enable PostgreSQL Row-Level Security and restrict MCP readonly credential columns`
- **Release Procedure:**
  1. Take a verified `pg_dump` snapshot before any schema change.
  2. Inspect pending SQL cleanly via `uv run alembic upgrade head --sql`.
  3. Run `uv run alembic upgrade head` and verify `uv run alembic current` outputs the expected `(head)`.
- **Rollback Procedure:**
  - If an application regression occurs without incompatible schema drops, roll back the application container first.
  - Only run `uv run alembic downgrade <prev_revision>` if no destructive data drop occurred, or restore from the pre-migration `pg_dump` snapshot when reverting data-bearing migrations.
- **MCP Role Check:** Confirm `icpe_mcp_readonly` (if provisioned) remains `NOSUPERUSER NOBYPASSRLS`, `default_transaction_read_only = on`, and lacks `SELECT` on `encrypted_credentials`.

---

## 6. Monitoring, Observability & Audit Logs

- **Health Probe:** Monitor `GET /api/v1/health` (`database == "ok"`, `redis == "ok"`). Alert on non-200 responses or degraded DB/Redis checks.
- **AI Provider Reliability & Budget Controls:**
  - Monitor `GET /api/v1/ai/logs` for elevated `timeout` / `error` / `open_circuit` rates (notably upstream 9Router 504 timeouts on heavy combo models) and `is_fallback == true` spikes.
  - Monitor `GET /api/v1/ai/usage` for token spikes and `estimated_cost_usd` vs `measured_cost_usd` (set `max_budget_usd_daily` on high-volume task profiles).
- **Configuration & Domain Audit Trail:**
  - `GET /api/v1/ai/audit-logs` (`domain_events` with `event_type = 'ai.config.updated'`) tracks provider updates, model registrations, and task routing/fallback rule changes per tenant and actor without exposing secrets.
  - `GET /api/v1/sites/{site_id}/sync/history` and `domain_events` (`site.sync.*`, `keyword.mapping.approved`, `intent.reviewed`) provide full synchronization and human-approval traceability.

---

## 7. Deployment & Recovery Procedure (Checklist)

1. Confirm GitHub Actions CI (`frontend` + `backend`) passes on the release commit.
2. Back up production PostgreSQL database (`pg_dump`) and record current `alembic current` revision.
3. Validate production environment variables (`ICPE_ENV=production`, `ICPE_AUTH_MODE=bearer_jwt`, `ICPE_JWT_SECRET`, `ICPE_CREDENTIAL_ENCRYPTION_KEY`, `ICPE_CORS_ORIGINS`, `DATABASE_URL`, `REDIS_URL`).
4. Run `uv run alembic upgrade head`.
5. Start FastAPI (`uvicorn icpe.main:app`) and TanStack Start / Nitro server (`node .output/server/index.mjs`).
6. Verify `/api/v1/health` returns `200 OK`, Bearer auth rejects unauthenticated `/api/v1/sites` calls (`401`), and authenticated UI smoke checks succeed with zero console errors.
7. **Recovery:** On failed rollout, halt traffic, restore application build (and DB backup or targeted `alembic downgrade` if needed), and re-verify `/api/v1/health` and RLS enforcement.
