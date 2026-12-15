# ADR-016: SEI Release Image Builds, GitHub Cost Reduction, and Phase 2 VM-per-Job Roadmap

- **Status:** Accepted (Workflows & Documentation); Phase 2 Proxmox VM-per-Job Pending Product Owner Approval
- **Date:** 2026-12-15
- **Related:** [ADR-014](./ADR-014-sei-phase1-runner-isolation-architecture.md), [ADR-015](./ADR-015-generalized-sei-pr-ci-and-status-reporting.md), [SEI Phase 1 Blueprint](../operations/sei-phase1-runner-blueprint.md), [Git Workflow](../development/git-workflow.md)

## Context

Following [ADR-014](./ADR-014-sei-phase1-runner-isolation-architecture.md) and [ADR-015](./ADR-015-generalized-sei-pr-ci-and-status-reporting.md), backend CI, frontend CI, and trusted PR commit status reporting were migrated to Shared Engineering Infrastructure (SEI) runners (`[self-hosted, linux, x64, sei-ephemeral]`). Two remaining workflows still referenced GitHub-hosted `ubuntu-latest` compute:

1. [`.github/workflows/release-images.yml`](../../.github/workflows/release-images.yml) (`Release Container Images`) — failed on `main` (`49589299081`) due to unavailable GitHub-hosted `ubuntu-latest` runners and consumed GitHub Actions cache (`type=gha`) for BuildKit layers.
2. `.github/workflows/ci.yml` (`ICPE CI`) — manual `workflow_dispatch` fallback on `ubuntu-latest` that duplicated the canonical SEI workflows.

At the same time, the repository must keep GitHub as the authoritative **Source Control and Workflow Control Plane** (branches, commits, PRs, code reviews, workflow triggers, commit statuses, and release metadata) while eliminating GitHub-hosted compute consumption and clarifying the exact trust boundary between Phase 1 OS-level ephemeral runners and the target Phase 2 Proxmox VM-per-job architecture.

## Decision

### 1. Workflow Classification & Execution Plane Assignment

Every GitHub Actions workflow in `.github/workflows/` is classified and assigned as follows:

| Workflow | Category | Trigger & Trust Boundary | Runner |
| --- | --- | --- | --- |
| `sei-backend-ci.yml` | CI / lint / mypy / Alembic migrations / pytest | Push-only (`main`, collaborator branches, `infra/sei-validation/**`); `contents: read` | `[self-hosted, linux, x64, sei-ephemeral]` |
| `sei-frontend-ci.yml` | CI / ESLint / `tsc` / Vitest / production build | Push-only (`main`, collaborator branches, `infra/sei-validation/**`); `contents: read` | `[self-hosted, linux, x64, sei-ephemeral]` |
| `release-images.yml` | Container image builds & GHCR publishing | `push` (`main`, `v*.*.*`), `workflow_dispatch`; repo guard; `packages: write` isolated from PRs | `[self-hosted, linux, x64, sei-ephemeral]` |
| `sei-pr-status-reporter.yml` | Trusted PR commit status reporting | `workflow_run` strictly from `main`; never checks out PR code; `GITHUB_TOKEN` only | `[self-hosted, linux, x64, sei-ephemeral]` |
| `ci.yml` | Legacy manual hosted fallback | **Retired** (removed in favor of canonical SEI workflows) | N/A |

### 2. Container Image Release & GitHub Cost Reduction

- Migrate `release-images.yml` from `ubuntu-latest` to `[self-hosted, linux, x64, sei-ephemeral]` with `if: github.repository == 'seoprime90/intelligent-content-studio'`.
- Preserve `permissions: contents: read` + `packages: write` strictly on `release-images.yml` (`main` / `v*.*.*` / `workflow_dispatch` only); never expose `packages: write` to PR validation jobs.
- Replace `type=gha` BuildKit cache with GHCR registry-backed cache (`type=registry,ref=ghcr.io/<owner>/icpe-backend:buildcache` and `icpe-frontend:buildcache`, `mode=max`) so BuildKit layer caching does not consume GitHub Actions cache storage and local Rootless Docker state can be wiped after every job.
- Retain GitHub as the authoritative control plane, GHCR registry, and release metadata store without modifying GitHub billing plans, repository visibility, or organization policies. (GHCR package storage/bandwidth and Git storage remain governed by GitHub's standard plan rules.)

### 3. Explicit Boundary: Phase 1 OS-Ephemeral vs. Phase 2 VM-per-Job Target

- **GitHub Control Plane:** Source control, PRs, workflow scheduling, `workflow_run` trusted `main` baseline, commit status API.
- **Trusted Controller:** `root` on `192.168.10.12` (`sei-jit-gen.sh` + `sei-cleanup.sh`, owning `/etc/sei-runner/app.pem`) and `main`-only `sei-pr-status-reporter.yml`.
- **Ephemeral Execution Plane (Current Phase 1):** Unprivileged `gh-runner` + Rootless Docker (`Concurrency = 1`), single-use JIT registration, and fail-closed post-job wipe of `/home/gh-runner` and Rootless Docker state. Phase 1 provides OS-user and user-namespace isolation on a single Proxmox KVM VM (`192.168.10.12`), **not** hypervisor VM-per-job isolation.
- **Target Phase 2 (Requires Separate PO Approval):** Dedicated Proxmox VM per CI job cloned from a clean golden image with an independent orchestrator and fail-closed VM destruction after each job. Any Proxmox or hypervisor configuration changes require explicit Product Owner authorization before implementation.

## Consequences

- Zero workflows in `.github/workflows/` request `ubuntu-latest` or any other GitHub-hosted runner label.
- `type=gha` Actions cache usage is eliminated from container image builds.
- Operational docs and CI governance accurately reflect the active SEI workflows and the Phase 1 vs. Phase 2 security boundary.
