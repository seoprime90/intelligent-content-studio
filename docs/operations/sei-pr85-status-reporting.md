# SEI PR Commit Status Reporting

> **Superseded / Generalized:** PR #85-only reporting was generalized in
> [ADR-015](../adr/ADR-015-generalized-sei-pr-ci-and-status-reporting.md) into
> [`.github/workflows/sei-pr-status-reporter.yml`](../../.github/workflows/sei-pr-status-reporter.yml)
> and
> [`.github/scripts/sei_pr_status_reporter.py`](../../.github/scripts/sei_pr_status_reporter.py),
> which support all PR branches (via [`sei-backend-ci.yml`](../../.github/workflows/sei-backend-ci.yml)
> and [`sei-frontend-ci.yml`](../../.github/workflows/sei-frontend-ci.yml)) while
> preserving backwards-compatible validation for `infra/sei-pr85-validation`.

## Purpose

PR validation on the ephemeral SEI self-hosted runner
(`[self-hosted, linux, x64, sei-ephemeral]`) runs via push-only workflows
(`SEI Backend CI`, `SEI Frontend CI`, and legacy `SEI PR85 Backend Validation` /
`SEI PR85 Frontend Validation`) rather than `pull_request` events.

The trusted `workflow_run` reporter bridges completed validation runs to GitHub
commit statuses on the corresponding open PR's exact current head SHA using three
standard contexts:

- `SEI / Backend`
- `SEI / Frontend`
- `SEI / Validation` (aggregate fail-closed gate)

## Activation Requirement (`main` Default Branch)

GitHub Actions `workflow_run` workflows only execute once the workflow definition is
present on the repository's default branch (`main`). Until this implementation is
merged to `main` and a validation run completes on `infra/sei-pr85-validation`,
GitHub will not automatically trigger `SEI PR85 Status Reporter`.

## Least-Privilege Permission Model

The reporter job uses only `${{ secrets.GITHUB_TOKEN }}` (no Personal Access Token
or custom repository secret) with explicit minimal permissions:

| Permission | Scope / Reason |
| --- | --- |
| `contents: read` | Check out the trusted reporter script from `main`. |
| `actions: read` | Query workflow runs on `infra/sei-pr85-validation` for the same `head_sha`. |
| `pull-requests: read` | Verify PR #85 is `open` and read its current `head.sha`. |
| `statuses: write` | Publish commit statuses onto PR #85's head SHA. |

## Security Assumptions & Provenance Guards

1. **Trusted code execution only:** The `workflow_run` job runs from `main`, checks out
   only `main`, never checks out `infra/sei-pr85-validation` or PR branch code, and
   never downloads or parses workflow artifacts.
2. **Strict allowlists:** Both the workflow YAML `if:` filter and the Python reporter
   require (fail-closed on missing or mismatched fields):
   - Repository `seoprime90/intelligent-content-studio` across `event.repository`,
     `workflow_run.repository`, `workflow_run.head_repository`, and PR `head.repo` /
     `base.repo` (missing identity fields or forks are rejected).
   - Exact workflow name & non-empty path pairs (`SEI Backend CI` /
     `.github/workflows/sei-backend-ci.yml`, `SEI Frontend CI` /
     `.github/workflows/sei-frontend-ci.yml`, or legacy PR #85 pairs); missing or
     spoofed paths are rejected.
   - `event == "push"` and non-`main` `head_branch`.
   - Target PR is `open`, targets `main`, and resides in the same repository.
3. **Commit lineage & anti-staleness check:**
   - Direct PR branch pushes require `validation_sha == pr.head.sha`.
   - Dedicated validation branches (`infra/sei-validation/pr-<N>` or
     `infra/sei-pr<N>-validation`) use GitHub's `compare` API between `pr.head.sha`
     and `validation_sha` to require `behind_by == 0` and diff restricted to the
     paired SEI workflow files.
4. **Validation workflow content & SHA-256 allowlist integrity:** Using
   `contents: read` at `validation_sha`, the reporter fetches both workflow files
   and verifies constant-time SHA-256 equality (`hmac.compare_digest`) against
   `main`'s checked-out `sei-backend-ci.yml` / `sei-frontend-ci.yml` baselines (or
   the approved SHA-256 digests in
   [`.github/scripts/sei_pr_status_reporter.py`](../../.github/scripts/sei_pr_status_reporter.py)
   for legacy `infra/sei-pr85-validation`). Any tampering fails closed.
5. **Fail-closed aggregate state & idempotency:** `SEI / Validation` is `success`
   only when both backend and frontend runs exist on the exact same `validation_sha`
   with `status == "completed"` and `conclusion == "success"`. Duplicate or
   out-of-order deliveries never downgrade newer runs or re-post identical statuses.
6. **No token/secret exposure:** `GITHUB_TOKEN` is passed via `env:` rather than
   shell string interpolation, and API error messages redact/omit request headers.

## Phase 1 SEI Ephemeral Runner Isolation Assessment

Based on [`deploy/sei/sei-actions-runner.service`](../../deploy/sei/sei-actions-runner.service),
[`deploy/sei/sei-jit-gen.sh`](../../deploy/sei/sei-jit-gen.sh),
[`deploy/sei/sei-cleanup.sh`](../../deploy/sei/sei-cleanup.sh), and
[`docs/adr/ADR-014-sei-phase1-runner-isolation-architecture.md`](../adr/ADR-014-sei-phase1-runner-isolation-architecture.md):

- **Privilege separation:** Runner execution runs as unprivileged `gh-runner`
  (`RUNNER_ALLOW_RUNASROOT=0`, no `sudo`, `/etc/sei-runner` is `0700 root:root`,
  `app.pem` is `0400 root:root`, `/opt/actions-runner` is `0755 root:root`).
- **Docker socket scope:** Active jobs receive `DOCKER_HOST=unix:///run/user/<gh-uid>/docker.sock`
  (an unprivileged Rootless Docker socket owned by `gh-runner`), **not** a rootful
  host `/var/run/docker.sock`.
- **Post-job teardown:** `ExecStopPost=+/usr/local/sbin/sei-cleanup.sh` runs as `root`
  in fail-closed mode (`cleanup.failed` / `home.clean`), shreds the single-use `tmpfs`
  `jitconfig`, stops Rootless Docker and `user@<uid>.service`, `SIGKILL`s all
  `gh-runner` processes, wipes `/home/gh-runner` and `/tmp` entries owned by
  `gh-runner`, and restarts Rootless Docker cleanly before the next job.
- **Residual Phase 1 boundary (why `pull_request` must stay blocked):** During an
  active job, executed workflow code shares the VM kernel, outbound VM network, and
  access to `gh-runner`'s Rootless Docker socket and job-scoped `GITHUB_TOKEN`. Because
  Phase 1 does not yet provide per-job disposable Proxmox VM snapshots (deferred to
  Phase 2+ in ADR-014), untrusted `pull_request` code must never run on
  `sei-ephemeral`. `sei-pr-status-reporter.yml` complies by running via
  `workflow_run` strictly from `main` without checking out PR or validation code.
