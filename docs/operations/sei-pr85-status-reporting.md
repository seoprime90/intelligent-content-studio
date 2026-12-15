# SEI PR #85 Commit Status Reporting

This document describes the `workflow_run`-based status reporter implemented in
[`.github/workflows/sei-pr85-status-reporter.yml`](../../.github/workflows/sei-pr85-status-reporter.yml)
and
[`.github/scripts/sei_pr85_status_reporter.py`](../../.github/scripts/sei_pr85_status_reporter.py).

## Purpose

PR #85 (`fix/gsc-seo-rankmath-integrations` -> `main`) is validated on the ephemeral
SEI self-hosted runner (`[self-hosted, linux, x64, sei-ephemeral]`) via push-only
workflows (`SEI PR85 Backend Validation` and `SEI PR85 Frontend Validation`) on the
dedicated validation branch `infra/sei-pr85-validation`. Because those workflows run
on `infra/sei-pr85-validation` rather than directly on `pull_request` events, their
results are not automatically attached to PR #85's head commit.

The reporter bridges completed `SEI PR85 Backend Validation` and
`SEI PR85 Frontend Validation` runs to GitHub commit statuses on PR #85's current
head SHA using three contexts:

- `SEI / PR85 Backend`
- `SEI / PR85 Frontend`
- `SEI / PR85 Validation` (combined gate)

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
   - Exact workflow name & non-empty path pairs (`SEI PR85 Backend Validation` /
     `.github/workflows/sei-pr85-backend.yml` and `SEI PR85 Frontend Validation` /
     `.github/workflows/sei-pr85-frontend.yml`); missing or spoofed paths are rejected.
   - `event == "push"` and `head_branch == "infra/sei-pr85-validation"`.
   - PR `#85` is `open`, targets `main`, and originates from
     `fix/gsc-seo-rankmath-integrations` in the same repository.
3. **Commit lineage & anti-staleness check:** Uses GitHub's `compare` API between
   PR #85's current `head.sha` and the validation `head_sha` to require
   `status == "ahead"`, `behind_by == 0`, and non-empty valid `files` data whose
   changed files match **exactly** `.github/workflows/sei-pr85-backend.yml` and
   `.github/workflows/sei-pr85-frontend.yml` (`added` or `modified`) with no extra,
   missing, or malformed entries.
4. **Validation workflow content & blob-SHA integrity:** Using `contents: read` at
   `validation_sha`, the reporter fetches both `.github/workflows/sei-pr85-backend.yml`
   and `.github/workflows/sei-pr85-frontend.yml`, checks blob SHA parity against the
   `compare` response when provided, strips YAML comments, and verifies fail-closed
   invariants: exact workflow `name:`, push-only trigger on `infra/sei-pr85-validation`
   (no `pull_request`, `pull_request_target`, `workflow_dispatch`, or `schedule`),
   `contents: read`-only permissions (no `: write` / `write-all`),
   `runs-on: [self-hosted, linux, x64, sei-ephemeral]`, no `docker.sock` or
   `privileged: true`, and presence of all required backend (`ruff format --check`,
   `ruff check`, `mypy`, `alembic upgrade head`, `pytest`) and frontend (`bun run lint`,
   `bunx tsc --noEmit`, `bun run test`, `bun run build`) commands.
5. **Fail-closed combined state:** `SEI / PR85 Validation` is marked `success` only
   when **both** backend and frontend runs exist on the **exact same validation
   `head_sha`** with `status == "completed"` and `conclusion == "success"`. Any
   non-success conclusion (`failure`, `cancelled`, `timed_out`, etc.) maps to
   `failure`; missing or in-progress runs map to `pending`.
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
  `sei-ephemeral`. `sei-pr85-status-reporter.yml` complies by running via
  `workflow_run` strictly from `main` without checking out PR or validation code.
