# ICPE Project Status & Internal Auth Roadmap

- **Base `main` SHA:** `1dd93d28c09011ffcf3d4fe0f115555899507bdc` (PR #11 `AUTH-05` merged)
- **Governing Architecture:** [ADR-005-internal-auth-architecture.md](../adr/ADR-005-internal-auth-architecture.md) (v3, Product Owner Approved)
- **Git Governance:** Temporary operational controls active under [git-workflow.md](../development/git-workflow.md) ([`RISK-GIT-001`](risk-register.md#risk-git-001))

---

## Current Project Stage & Auth Roadmap

ICPE is advancing through the **Internal Authentication & Tenant Isolation Foundation** (`AUTH-01` through `AUTH-08` per ADR-005 §16.1).

| Work Item | Stage / Status | Verified Scope | Dependencies |
| --- | --- | --- | --- |
| **`AUTH-01`** | **Done / Merged** (PR #6, `ecf4e2a7d83de4cf2a91865422d8606927570999`) | ORM auth models, migration `0004_internal_auth`, NOLOGIN DB roles, RLS, append-only auth audit events. | None |
| **`AUTH-02`** | **Done / Merged** (PR #7, `fd5215ebf30914b6c531690fc11327348edc0e5a`) | Auth API, Argon2id passwords, Ed25519 JWTs, CSRF, rate limiting, isolated auth pool, PG17 coverage. | None |
| **`AUTH-03`** | **Done / Merged** (PR #9, `290f5df968c5702efea293141553bcefa14c8d27`) | Removed legacy HS256 auth, added Redis AuthzCache and authoritative tenant context. | None |
| **`AUTH-04`** | **Done / Merged** (PR #10, `25389abe4aa982d09776bde54ef4a070aeaa3499`) | Centralized role checks, tenant memberships/invitations, owner locking, invite rate limits. | None |
| **`AUTH-05`** | **Done / Merged** (PR #11, `1dd93d28c09011ffcf3d4fe0f115555899507bdc`) | Domain `get_tenant_db()`, distinct auth/runtime DSNs, worker session lifecycle, PG17 RLS/runtime regression coverage. | None |
| **`AUTH-06`** | **In Progress** on `feature/auth-06-operator-cli` (Pending PR Review & Merge) | Operator CLI tests and operating procedures for tenant owner bootstrap and password reset. | `AUTH-01`, `AUTH-02`; PR review & merge |
| **`AUTH-07`** | **Pending** | TanStack Start `AuthProvider`, `/login` UI, in-memory tokens, `navigator.locks` + `BroadcastChannel` refresh in `src/lib/api/icpeClient.ts`, `401` gating in `SiteContext.tsx`. | `AUTH-02`, `AUTH-04` |
| **`AUTH-08`** | **Pending** | Target container cgroup Argon2id benchmark, proxy `--forwarded-allow-ips` E2E validation, and launch security regression gates. | `AUTH-01`–`AUTH-07` |

## Known Open Items & Pre-Deploy Prerequisites
- **ADR-005 Text Sync (`§5.1`, `§6.2`, `§8`):** Proposed non-breaking sync diff for `AUTH-02` closure decisions (`1–128` login length, uniform `401`, Redis outage policy, mandatory Origin check) remains unapplied pending separate explicit PO approval.
- **Production Environment Prerequisites:** Non-owner `icpe_auth_login` (`WITH INHERIT TRUE, SET FALSE, ADMIN FALSE`) and `icpe_app_runtime` DB roles, owner-seeded `ai_capabilities` catalog rows on freshly migrated databases (`icpe_app_runtime` holds `SELECT`-only on `ai_capabilities`), Secret-Manager `ICPE_AUTH_DATABASE_URL` and runtime `DATABASE_URL`, `--forwarded-allow-ips=<CIDR>`, edge per-IP rate limits, `ICPE_CORS_ORIGINS`, and Redis TLS/eviction configuration.
