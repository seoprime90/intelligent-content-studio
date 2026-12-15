# ADR-015: Generalized SEI PR CI Integration & Trusted Commit Status Reporting

- **Status:** Proposed
- **Date:** 2026-12-15
- **Related:** [ADR-014](./ADR-014-sei-phase1-runner-isolation-architecture.md), [CI Workflow](../../.github/workflows/ci.yml), [SEI Status Reporting](../operations/sei-pr85-status-reporting.md), [Git Workflow](../development/git-workflow.md)

## Context

1. The standard GitHub-hosted workflow ([`.github/workflows/ci.yml`](../../.github/workflows/ci.yml), `runs-on: ubuntu-latest`) currently fails before step execution (`runner_id=0`, no runner allocated), blocking PR checks across the repository.
2. Per [ADR-014](./ADR-014-sei-phase1-runner-isolation-architecture.md), Phase 1 SEI ephemeral runners (`[self-hosted, linux, x64, sei-ephemeral]`) provide two-user OS separation (`root` controller + unprivileged `gh-runner`), Rootless Docker, single-use JIT config, and fail-closed post-job wipe (`sei-cleanup.sh`), but still execute on a shared VM kernel. Therefore, **`pull_request` events must never trigger `[self-hosted, linux, x64, sei-ephemeral]`** because external/untrusted PR workflows could execute on the self-hosted runner.
3. PR #87 introduced a `workflow_run` reporter hardcoding PR #85 (`fix/gsc-seo-rankmath-integrations`), branch `infra/sei-pr85-validation`, and static workflow hashes. Future PRs require a generalized, tamper-resistant SEI validation and status reporting pipeline.

## Decision

Separate **execution** (push-only on `sei-ephemeral`) from **trust verification and status publication** (`workflow_run` strictly from `main`):

1. **General Push-Only SEI Validation Workflows (`main`):**
   - [`.github/workflows/sei-backend-ci.yml`](../../.github/workflows/sei-backend-ci.yml) (`SEI Backend CI`) and [`.github/workflows/sei-frontend-ci.yml`](../../.github/workflows/sei-frontend-ci.yml) (`SEI Frontend CI`) run on `[self-hosted, linux, x64, sei-ephemeral]` **only** on `push` to `main`, standard collaborator branch prefixes (`feat/**`, `feature/**`, `fix/**`, `chore/**`, `docs/**`, `test/**`, `ops/**`, `refactor/**`), and `infra/sei-validation/**`.
   - Neither workflow accepts `pull_request` or `pull_request_target` triggers, blocking external forks at GitHub's trigger boundary.
   - Both run the complete backend (Ruff format/lint, strict Mypy, Alembic upgrade/downgrade/upgrade, MinIO + PostgreSQL 17 + Redis 7 `pytest`) and frontend (ESLint, `tsc --noEmit`, Vitest, Vite + Nitro build) quality gates with `permissions: contents: read`.
2. **Trusted `main`-Only `workflow_run` Status Reporter:**
   - [`.github/workflows/sei-pr-status-reporter.yml`](../../.github/workflows/sei-pr-status-reporter.yml) triggers on `workflow_run` (`completed`) for `SEI Backend CI`, `SEI Frontend CI`, and legacy `SEI PR85 Backend Validation` / `SEI PR85 Frontend Validation`.
   - GitHub executes `workflow_run` workflows strictly from the default branch (`main`). The reporter checks out **only `main`**, never checks out PR or validation code, and never reads workflow artifacts.
   - Using `GITHUB_TOKEN` with minimal permissions (`contents: read`, `actions: read`, `pull-requests: read`, `statuses: write`), [`.github/scripts/sei_pr_status_reporter.py`](../../.github/scripts/sei_pr_status_reporter.py) verifies:
     - Repository & `head_repository` match `seoprime90/intelligent-content-studio` (no forks).
     - `event == "push"` and allowlisted `(name, path)` workflow pair.
     - Open PR targeting `main` in the same repository:
       - Direct PR branch pushes require `validation_sha == pr.head.sha` (stale runs rejected).
       - Dedicated validation branches (`infra/sei-validation/pr-<N>` or `infra/sei-pr<N>-validation`) require `compare(pr.head.sha, validation_sha)` with `behind_by == 0` and diff restricted to the validation workflow files.
     - **Dynamic SHA-256 workflow integrity:** For `SEI Backend CI` / `SEI Frontend CI`, the reporter fetches `.github/workflows/sei-backend-ci.yml` and `.github/workflows/sei-frontend-ci.yml` at `validation_sha` (with blob-SHA parity against `compare` when applicable) and verifies constant-time SHA-256 equality against `main`'s checked-out copies. Any PR-branch tampering with CI workflow definitions fails closed. (Legacy PR #85 workflows remain verified against their approved SHA-256 allowlist.)
     - **Paired commit correlation & idempotency:** `SEI / Validation` is `success` only when both `SEI / Backend` and `SEI / Frontend` are `completed` + `success` on the exact same `validation_sha`. Duplicate or out-of-order events never downgrade newer runs or re-publish identical statuses.
3. **`.github/workflows/ci.yml` Hosted-Runner Decoupling:**
   - Keep `Frontend Lint, Typecheck, Test & Build` and `Backend Lint, Mypy, Migrations & Pytest` intact in `ci.yml` under `workflow_dispatch` so hosted runs remain available manually without blocking PRs on unavailable `ubuntu-latest` runners or weakening any quality gate.

## Trust Boundary Summary

| Component | Code Executed From | Privileges / Access |
| --- | --- | --- |
| `SEI Backend CI` / `SEI Frontend CI` | Pushed branch (collaborators only; no forks) | `contents: read`, Rootless Docker (`gh-runner`), ephemeral Postgres/Redis/MinIO, wiped post-job |
| `SEI PR Status Reporter` | Strictly `main` (`workflow_run`) | `contents: read`, `actions: read`, `pull-requests: read`, `statuses: write` (`GITHUB_TOKEN` only) |
| Untrusted / Fork `pull_request` | Blocked from SEI | Cannot trigger `push` on upstream branches; never reaches `sei-ephemeral` |

## Consequences

- Every collaborator PR receives independent, tamper-checked `SEI / Backend`, `SEI / Frontend`, and `SEI / Validation` commit statuses on its exact `pr.head.sha` without PATs or PR workflow tampering risk.
- PRs that intentionally modify `.github/workflows/sei-backend-ci.yml` or `sei-frontend-ci.yml` will intentionally fail the `main`-parity SHA-256 check in the status reporter (fail-closed) and must be verified via the push check runs + independent review before merging to `main`.
- **Operational note:** In git, [`deploy/sei/sei-jit-gen.sh`](../../deploy/sei/sei-jit-gen.sh) still lists `sei-phase1` in its JIT payload while live workflows target `sei-ephemeral`; infrastructure files are left untouched per Phase 1 change boundaries and documented for operator alignment.
