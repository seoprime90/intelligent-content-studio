# ICPE Project Status & Internal Auth Roadmap

- **Base `main` SHA:** `cb9832b` (`SEI PR CI & Status Reporting` merged in PR #88)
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
| **`AUTH-06`** | **Done / Merged** (PR #12, `e860bbc3d01215a8860d78bb66ac6697ad2d129f`) | Operator CLI tests and operating procedures for tenant owner bootstrap and password reset. | `AUTH-01`, `AUTH-02` |
| **`AUTH-07`** | **Partially Done / Merged** (`BE-01` PR #13 `db84fbfa`; `T1`–`T6` PRs #14–#19 `a964d58b`, `b1423de2`, `87bedd8c`, `55e92fbb`, `80350220`, `dbe071a4`; `AUTH-07-T7` deferred) | `must_change_password` enforcement, auth-aware API client & Vite `/api` proxy, Web Locks + BroadcastChannel refresh, `AuthProvider`, `/login` & invite routes, app-shell guards, and domain auth/demo gating. | `AUTH-02`, `AUTH-04` |
| **`AUTH-08`** | **Done / Merged (`T1`–`T3`)** (PRs #63–#65, `17a4758`, `3ec73c3`, `e8a496d`) | Production HTTPS CORS & Redis TLS config validation, Uvicorn `--forwarded-allow-ips` E2E proxy tests, and standalone Argon2id benchmark script. | `AUTH-01`–`AUTH-07` |

## Known Open Items & Pre-Deploy Prerequisites
- **ADR-005 Text Sync (`§5.1`, `§6.2`, `§8`):** Proposed non-breaking sync diff for `AUTH-02` closure decisions (`1–128` login length, uniform `401`, Redis outage policy, mandatory Origin check) remains unapplied pending separate explicit PO approval.
- **Production Environment Prerequisites:** Non-owner `icpe_auth_login` (`WITH INHERIT TRUE, SET FALSE, ADMIN FALSE`) and `icpe_app_runtime` DB roles, owner-seeded `ai_capabilities` catalog rows on freshly migrated databases (`icpe_app_runtime` holds `SELECT`-only on `ai_capabilities`), Secret-Manager `ICPE_AUTH_DATABASE_URL` and runtime `DATABASE_URL`, `--forwarded-allow-ips=<CIDR>`, edge per-IP rate limits, `ICPE_CORS_ORIGINS`, and Redis TLS/eviction configuration.

---

## Content Production Roadmap (CP-01 through CP-06)

| Phase | Status | References |
| --- | --- | --- |
| **`CP-01`** | **Completed** (PR #25, `d6cfecef1335d776e42821b05a3474baa931a353`) | Content Projects & AI-generated Briefs |
| **`CP-02`** | **Completed** (PR #27, `dbd298d59abaafe2536c0ae87f4d05396d35d377`) | [content-production-cp02.md](../architecture/content-production-cp02.md) |
| **`CP-03`** | **Completed** (PRs #28–#30, `fe0da7b`, `d3c8682`, `31bf6aa`) | SEO Enrichment, Hybrid Linking & `/seo` Workspace |
| **`CP-04`** | **Completed** (PRs #31–#35, `1ded743bb1b5732159e9e3069996fb44864a60c8`) | [content-production-cp04.md](../architecture/content-production-cp04.md), [ADR-006](../adr/ADR-006-wordpress-ssrf-network-isolation.md), [ADR-007](../adr/ADR-007-rankmath-write-and-partial-sync.md), [ADR-008](../adr/ADR-008-async-worker-and-idempotent-drafts.md) |
| **`CP-05`** | **Completed** (PRs #38, #40, #41, #42; final squash `8224cfb67b59e633984451c99751268b9968b62d`; post-merge `ICPE CI` run `48016111196` passed) | [content-production-cp05.md](../architecture/content-production-cp05.md), [ADR-009](../adr/ADR-009-canonical-media-ownership-and-minio-storage.md), [ADR-010](../adr/ADR-010-media-processing-and-wordpress-media-sync-workers.md) |
| **`CP-06`** | **Completed** (CP06-PR1–PR5 merged in PRs #44–#48; DEF-CP06-01 fixed in PR #49) | [content-production-cp06.md](../architecture/content-production-cp06.md) |
| **`CP07-PR0`** | **Completed** (PR #52, `1b7626bdffb3fe94995300952e8a26a014eeef24`) | [worker-runtime.md](worker-runtime.md), [ADR-010](../adr/ADR-010-media-processing-and-wordpress-media-sync-workers.md) |
| **`CP07-PR1`** | **Completed** (PR #53, `a3d0edc`) | [content-production-cp07.md](../architecture/content-production-cp07.md), [ADR-011](../adr/ADR-011-cp07-workflow-state-and-execution.md), [ADR-012](../adr/ADR-012-cp07-n8n-trust-boundary.md), [ADR-013](../adr/ADR-013-cp07-human-approval-and-recovery.md) |
| **`CP07-PR2`** | **Completed** (PRs #54–#56, `b376eab`, `75ebf3f`, `ceccd82`) | `0014_cp07_workflow_core`, FORCE RLS, `WorkflowService`, `WorkflowApprovalService`, API v1 & two-phase `/decide` sync |
| **`CP07-PR3`** | **Completed** (PR #57, `6a6c82b`) | `TenantPostgresCheckpointSaver`, V1 graph, `WorkflowCoordinatorWorker` |
| **`CP07-PR4`** | **Deferred** (Optional) | [ADR-012](../adr/ADR-012-cp07-n8n-trust-boundary.md) (`CP07_N8N_ENABLED` deferred; requires separate PO authorization) |
| **`CP07-PR5`** | **Completed** (PR #58, `5c9c9f3`) | `/workflows` Persian RTL UI, approval inbox, controls, event timeline |
| **`CP07-PR6a`** | **Completed** (PR #59, `af5124c`) | `waiting_external` reconciliation, LangGraph resume semantics, checkpoint corruption quarantine |
| **`CP07-PR6b`** | **Completed** (PR #60, `678269d`) | Fault injection, terminal WP states, infra resilience, and two-tenant PG17 RLS suite |
| **`CP07-PR6c`** | **Completed** (PR #61, `9484d7a`) | [cp07-workflow-runbooks.md](cp07-workflow-runbooks.md), [worker-runtime.md](worker-runtime.md), [production-readiness-checklist.md](production-readiness-checklist.md) |

---

## Active Infrastructure & Product Continuation Tasks

| Task ID | Owner | Acceptance Criteria | Dependencies | Risk | Test Plan | Status |
| --- | --- | --- | --- | --- | --- | --- |
| **`SEI-CI-01`** | Engineering Manager / Architect | `sei-backend-ci.yml`, `sei-frontend-ci.yml`, and `sei-pr-status-reporter.yml` execute on SEI and publish `SEI / Backend`, `SEI / Frontend`, `SEI / Validation` | `ADR-014`, `ADR-015` | Medium | Push validation on PRs + `main` | **Completed** (PRs #86–#88) |
| **`SEI-CI-02`** | Engineering Manager / Architect | `release-images.yml` migrated from `ubuntu-latest` to `[self-hosted, linux, x64, sei-ephemeral]` with `type=registry` GHCR cache | `SEI-CI-01` | Medium | SEI PR validation; dry-run/main push on PO merge | **In Review** (PR #89) |
| **`SEI-CI-03`** | Engineering Manager / Architect | Retire `ci.yml` (`ubuntu-latest` fallback) and document Phase 1 vs. Phase 2 boundaries in `ADR-016` | `SEI-CI-01`, `SEI-CI-02` | Low | SEI PR validation + doc link review | **In Review** (PR #90) |
| **`SEI-VM-01`** | Infrastructure / PO Approval | Proxmox VM-per-job golden-image cloning, orchestrator, and fail-closed destruction verified end-to-end | PO hypervisor approval | High | End-to-end VM create/job/destroy test | **Blocked (Awaiting PO Approval)** |
| **`PR-85`** | Integration / Engineering | GSC PEM normalization, SEO feedback, Rank Math sync; do not weaken `sei-pr-status-reporter.py` checks | `SEI-CI-01` | Medium | `SEI / PR85 Validation` + PO merge approval | **Open (Awaiting PO Merge)** |
