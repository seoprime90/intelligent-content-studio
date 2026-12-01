# ICPE Project Status & Internal Auth Roadmap

- **Last Verified Baseline (`origin/main`):** `fd5215ebf30914b6c531690fc11327348edc0e5a` (PR #7 merged via Squash at `2026-12-01T21:44:50Z`)
- **Post-Merge CI Status:** `success` (GitHub Actions run `46752271860` — `Frontend Lint, Typecheck, Test & Build` and `Backend Lint, Mypy, Migrations & Pytest` passed)
- **Governing Architecture:** [ADR-005-internal-auth-architecture.md](../adr/ADR-005-internal-auth-architecture.md) (v3, Product Owner Approved)
- **Git Governance:** Temporary operational controls active under [git-workflow.md](../development/git-workflow.md) ([`RISK-GIT-001`](risk-register.md#risk-git-001))

---

## 1. Current Project Stage & Roadmap Status

ICPE is actively executing the **Internal Authentication & Tenant Isolation Foundation** (`AUTH-01` through `AUTH-08` per ADR-005 §16.1). Foundation M0/M1 (TanStack Start RTL frontend + FastAPI SEO/AI domain engines + PostgreSQL 17 / Redis 7 local stack + CI) is complete.

| Work Item | Stage / Status | Verified Evidence / Scope | Blocking Dependencies |
| --- | --- | --- | --- |
| **`AUTH-01`** | **Done** (`Merged`, PR #6, `ecf4e2a7d83de4cf2a91865422d8606927570999`) | ORM auth models ([`auth_models.py`](../../backend/src/icpe/db/auth_models.py)), Alembic migration [`0004_internal_auth.py`](../../backend/alembic/versions/0004_internal_auth.py) (`NOLOGIN` roles `icpe_app_runtime`, `icpe_auth_lookup`, `icpe_mcp_readonly`; `FOR ALL` domain RLS; `tenants_auth_lookup_*` RLS; append-only `auth_security_events` triggers; MCP credential column isolation). | None |
| **`AUTH-02`** | **Done** (`Merged`, PR #7, `fd5215ebf30914b6c531690fc11327348edc0e5a`) | 8 endpoints at [`api/v1/auth.py`](../../backend/src/icpe/api/v1/auth.py), bounded Argon2id with cancellation-safe permit tracking ([`passwords.py`](../../backend/src/icpe/security/passwords.py)), Ed25519 `EdDSA` JWT keyring ([`tokens.py`](../../backend/src/icpe/security/tokens.py)), Origin/Referer + double-submit CSRF ([`csrf.py`](../../backend/src/icpe/security/csrf.py)), Redis outage matrix ([`rate_limit.py`](../../backend/src/icpe/security/rate_limit.py)), isolated `get_auth_db()` pool ([`session.py`](../../backend/src/icpe/db/session.py)), `CORSMiddleware` prod header hardening ([`main.py`](../../backend/src/icpe/main.py)), and PG17 Track A/Track B isolation, concurrency, overload & proxy-IP suites. | None |
| **`AUTH-03`** | **Next — Ready for Security Design Review** | Harden [`get_tenant_context`](../../backend/src/icpe/security/auth.py) with `Ed25519KeyRing`, `<= 30s` Redis `authz:<user_id>:<tenant_id>` cache + Redis-down DB fallback, `0s` authoritative DB bypass on sensitive routes (`sites.py` mutations/integrations & `ai.py` admin/audit routes), `TenantContext.user_id`, and `ICPE_JWT_SECRET` legacy deprecation check. | Security & PO review of `AUTH-03` design criteria |
| **`AUTH-04`** | **Pending** | Enforce `require_roles(...)` RBAC matrix (`owner`, `admin`, `editor`, `viewer`) across `/api/v1/*` + `/api/v1/tenants/{members,invitations}` and existing-user invitation acceptance. | `AUTH-03` |
| **`AUTH-05`** | **Pending** | Replace domain `get_db()` with `get_tenant_db()` (`SELECT set_config('app.current_tenant_id', ..., true)` via `icpe_app_runtime`), enforce distinct auth vs runtime DSNs in prod config, and align [`production-readiness-checklist.md`](production-readiness-checklist.md) (`0004` `app.current_tenant_id`). | `AUTH-01`, `AUTH-03` |
| **`AUTH-06`** | **Pending** | Implement `icpe auth bootstrap-admin` and `icpe auth reset-password` CLIs with masked stdin/getpass input and `auth_security_events` audit logs. | `AUTH-01`, `AUTH-02` |
| **`AUTH-07`** | **Pending** | Frontend TanStack Start `AuthProvider`, `/login` UI, in-memory access + CSRF tokens, `navigator.locks` + `BroadcastChannel` refresh & `409` recovery in `src/lib/api/icpeClient.ts`, and `401` sign-in gating in `SiteContext.tsx`. | `AUTH-02`, `AUTH-04` |
| **`AUTH-08`** | **Pending** | Target container cgroup Argon2id latency/RSS benchmark, production proxy `--forwarded-allow-ips` E2E verification, security regression suite, and CI launch gates. | `AUTH-01`–`AUTH-07` |

---

## 2. Verified Integration Gaps & Operational Prerequisites

1. **Legacy Bearer Dependency (`AUTH-03`):** All 9 domain API routers ([`ai.py`](../../backend/src/icpe/api/v1/ai.py), [`sites.py`](../../backend/src/icpe/api/v1/sites.py), `sync.py`, `inventory.py`, `keywords.py`, `mappings.py`, `intent.py`, `clusters.py`, `intelligence.py`) still use legacy `HS256` [`get_tenant_context`](../../backend/src/icpe/security/auth.py) rather than `Ed25519KeyRing` + DB/Redis membership & `token_version` checks.
2. **Legacy Domain DB Dependency (`AUTH-05`):** Domain endpoints still inject `get_db()` (`DATABASE_URL`) rather than `get_tenant_db()` (`icpe_app_runtime` + `SELECT set_config('app.current_tenant_id', ..., true)`).
3. **ADR-005 & Operations Checklist Sync:**
   - Proposed non-breaking `ADR-005` text sync (`§5.1`, `§6.2`, `§8` aligning login `1–128` verification bounds, non-enumeration `401`, Redis-outage matrix, and mandatory `Origin` check) remains unapplied pending explicit Product Owner approval.
   - [`production-readiness-checklist.md`](production-readiness-checklist.md) still references `0003` (`app.tenant_id` instead of `0004` `app.current_tenant_id`) and pre-`AUTH-02` JWT configuration; update cleanly under `AUTH-05`/docs sync.
4. **Deployment Prerequisites (External to Repo):** Provisioning production `icpe_auth_login` (`WITH INHERIT TRUE, SET FALSE, ADMIN FALSE`) and `icpe_app_runtime` roles, Secret-Manager `ICPE_AUTH_DATABASE_URL`, `--forwarded-allow-ips=<CIDR>`, edge per-IP rate limits on `/login` and `/refresh`, Redis TLS/eviction policy, and `ICPE_CORS_ORIGINS`.

---

## 3. AUTH-03 Implementation-Ready Task Breakdown

*(Execution blocked pending security & Product Owner review of `AUTH-03` design decisions.)*

| Task ID | Description & Scope | Owner | Dependencies | Expected Files |
| --- | --- | --- | --- | --- |
| **`AUTH-03-T1`** | Add `icpe_authz_cache_ttl_seconds: int = 30` (validated `0..30`) to `Settings`; align legacy `ICPE_JWT_SECRET` deprecation decision per PO review. | Platform Engineer | PO decision on `ICPE_JWT_SECRET` | `backend/src/icpe/config.py` |
| **`AUTH-03-T2`** | Implement `AuthzCache` (`authz:{user_id}:{tenant_id}` Redis JSON store, hard TTL `<= 30s`, Redis-outage graceful bypass to DB, never serving stale `token_version` mismatch). | Security Engineer | `AUTH-03-T1` | `backend/src/icpe/security/authz_cache.py` *(new)*, `backend/src/icpe/security/__init__.py` |
| **`AUTH-03-T3`** | Upgrade [`security/auth.py`](../../backend/src/icpe/security/auth.py) to async `Ed25519KeyRing` verification + `TenantContext(tenant_id, actor, role, user_id)` + `get_auth_db()` + `AuthRepository.set_tx_auth_context`, exposing `get_tenant_context` (`<= 30s` cache) and `get_authoritative_tenant_context` (`0s` DB check), while preserving `dev_header` ONLY in non-production `dev_header` mode when no Bearer JWT is presented. | Security Engineer | `AUTH-03-T2` | `backend/src/icpe/security/auth.py`, `backend/src/icpe/api/deps.py` |
| **`AUTH-03-T4`** | Wire `get_authoritative_tenant_context` onto all ADR-005 §6.2 sensitive routes in [`sites.py`](../../backend/src/icpe/api/v1/sites.py) (`POST /sites`, `PATCH /sites/{id}`, `PUT /sites/{id}/integrations/*`) and [`ai.py`](../../backend/src/icpe/api/v1/ai.py) (`/providers*`, `POST /models*`, `/task-profiles*`, `/routing-rules*`, `/fallback-rules*`, `/usage`, `/logs`, `/audit-logs`). | Backend API Engineer | `AUTH-03-T3` | `backend/src/icpe/api/v1/sites.py`, `backend/src/icpe/api/v1/ai.py` |
| **`AUTH-03-T5`** | Update `test_bearer_jwt_required_when_configured` ([`test_health_and_auth.py`](../../backend/tests/test_health_and_auth.py)) to `EdDSA` + seeded DB rows and add dedicated `AUTH-03` tests (claim/alg rejection, `X-Tenant-Id` spoof immunity, `token_version` invalidation, `<= 30s` cache hit/expiry, `0s` bypass on sensitive routes even with warm cache, Redis-outage DB fallback, DB-down fail-closed, `dev_header` regression suite). | QA / Security Engineer | `AUTH-03-T4` | `backend/tests/test_health_and_auth.py`, `backend/tests/test_auth_context.py` *(new)* |
