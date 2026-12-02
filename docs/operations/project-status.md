# ICPE Project Status & Internal Auth Roadmap

- **Base `main` SHA:** `fd5215ebf30914b6c531690fc11327348edc0e5a` (PR #7 `AUTH-02` merged via Squash)
- **Governing Architecture:** [ADR-005-internal-auth-architecture.md](../adr/ADR-005-internal-auth-architecture.md) (v3, Product Owner Approved)
- **Git Governance:** Temporary operational controls active under [git-workflow.md](../development/git-workflow.md) ([`RISK-GIT-001`](risk-register.md#risk-git-001))

---

## Current Project Stage & Auth Roadmap

ICPE is advancing through the **Internal Authentication & Tenant Isolation Foundation** (`AUTH-01` through `AUTH-08` per ADR-005 §16.1).

| Work Item | Stage / Status | Verified Scope | Dependencies |
| --- | --- | --- | --- |
| **`AUTH-01`** | **Done** (`Merged`, PR #6, `ecf4e2a7d83de4cf2a91865422d8606927570999`) | ORM auth models ([`auth_models.py`](../../backend/src/icpe/db/auth_models.py)), Alembic migration [`0004_internal_auth.py`](../../backend/alembic/versions/0004_internal_auth.py) (`NOLOGIN` DB roles, `FOR ALL` domain RLS, `tenants_auth_lookup_*` RLS, append-only `auth_security_events`). | None |
| **`AUTH-02`** | **Done** (`Merged`, PR #7, `fd5215ebf30914b6c531690fc11327348edc0e5a`) | 8 endpoints at [`api/v1/auth.py`](../../backend/src/icpe/api/v1/auth.py), cancellation-safe bounded Argon2id ([`passwords.py`](../../backend/src/icpe/security/passwords.py)), Ed25519 `EdDSA` JWT keyring ([`tokens.py`](../../backend/src/icpe/security/tokens.py)), Origin/Referer + CSRF ([`csrf.py`](../../backend/src/icpe/security/csrf.py)), Redis outage limiter ([`rate_limit.py`](../../backend/src/icpe/security/rate_limit.py)), isolated `get_auth_db()` pool ([`session.py`](../../backend/src/icpe/db/session.py)), and PG17 concurrency/role tests. | None |
| **`AUTH-03`** | **Implemented on Feature Branch (`AUTH-03-T1`–`T5` — Pending PR Review & Merge)** | Removed legacy `HS256` & `ICPE_JWT_SECRET` from API auth (`CredentialVault` uses dedicated dev seed only in non-prod); implemented bounded `<= 30s` Redis [`AuthzCache`](../../backend/src/icpe/security/authz_cache.py) with DB fallback; upgraded [`auth.py`](../../backend/src/icpe/security/auth.py) with async `Ed25519KeyRing` + `get_auth_db()` verification (`401` invalid/disabled/locked/`tv`, `403` missing/suspended membership, `503` DB down); wired `get_authoritative_tenant_context` (`0s`) across sensitive routes in [`sites.py`](../../backend/src/icpe/api/v1/sites.py) & [`ai.py`](../../backend/src/icpe/api/v1/ai.py); verified all 9 domain routers & regression tests. | PR review & PO merge approval |
| **`AUTH-04`** | **Next** | Server-side `require_roles(...)` RBAC matrix (`owner`, `admin`, `editor`, `viewer`) + `/api/v1/tenants/members` & `/api/v1/tenants/invitations` endpoints. | `AUTH-03` |
| **`AUTH-05`** | **Pending** | Domain `get_tenant_db()` (`SELECT set_config('app.current_tenant_id', ..., true)` via `icpe_app_runtime`), distinct auth vs runtime DSN enforcement, and [`production-readiness-checklist.md`](production-readiness-checklist.md) `0004` sync. | `AUTH-01`, `AUTH-03` |
| **`AUTH-06`** | **Pending** | Operator CLI (`icpe auth bootstrap-admin`, `icpe auth reset-password`) with masked input and `auth_security_events` audit logs. | `AUTH-01`, `AUTH-02` |
| **`AUTH-07`** | **Pending** | TanStack Start `AuthProvider`, `/login` UI, in-memory tokens, `navigator.locks` + `BroadcastChannel` refresh in `src/lib/api/icpeClient.ts`, `401` gating in `SiteContext.tsx`. | `AUTH-02`, `AUTH-04` |
| **`AUTH-08`** | **Pending** | Target container cgroup Argon2id benchmark, proxy `--forwarded-allow-ips` E2E validation, and launch security regression gates. | `AUTH-01`–`AUTH-07` |

## Known Open Items & Pre-Deploy Prerequisites
- **ADR-005 Text Sync (`§5.1`, `§6.2`, `§8`):** Proposed non-breaking sync diff for `AUTH-02` closure decisions (`1–128` login length, uniform `401`, Redis outage policy, mandatory Origin check) remains unapplied pending separate explicit PO approval.
- **Operations Checklist Update:** Align [`production-readiness-checklist.md`](production-readiness-checklist.md) with `0004` (`app.current_tenant_id`, `icpe_auth_login`) and Ed25519 env vars under `AUTH-05` / docs follow-up.
- **Production Environment Prerequisites:** Non-owner `icpe_auth_login` (`WITH INHERIT TRUE, SET FALSE, ADMIN FALSE`) and `icpe_app_runtime` DB roles, Secret-Manager `ICPE_AUTH_DATABASE_URL`, `--forwarded-allow-ips=<CIDR>`, edge per-IP rate limits, `ICPE_CORS_ORIGINS`, and Redis TLS/eviction configuration.
