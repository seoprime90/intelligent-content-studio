# ADR-014: SEI Phase 1 Self-Hosted CI Runner & Job Isolation Architecture

- **Status:** Proposed (Revised per Architecture Review — Awaiting Product Owner Approval)
- **Date:** 2026-12-13
- **Related:** [SEI Phase 1 Blueprint](../operations/sei-phase1-runner-blueprint.md), [CI Workflow](../../.github/workflows/ci.yml), [Risk Register](../operations/risk-register.md)

## Context

Shared Engineering Infrastructure (SEI) Phase 1 establishes a dedicated CI node on a Proxmox KVM virtual machine (`192.168.10.12`, Debian 13 `trixie`, 6 vCPU, 7.7 GiB RAM, 74.9 GiB disk) with `seoprime90/intelligent-content-studio` (a private repository) as the initial consumer.

An architecture review of the initial proposal identified critical threat-model gaps if `actions/runner` and Rootless Docker share the same unprivileged `gh-runner` account without a separate root-owned control plane and post-job state wipe:
1. Workflow code running as `gh-runner` (or a PR modifying `.github/workflows/ci.yml` to remove `container:`) can access `gh-runner`'s Rootless Docker socket, writable workspace, and sibling `gh-runner` processes.
2. `systemd` `Restart=always` on a persistent user home directory without forced process termination and state wipe can reuse a compromised execution environment across jobs.
3. Moving `cgr.dev/chainguard/minio` into GitHub Actions `services:` has compatibility constraints (Chainguard images are distroless without `/bin/sh` or `curl`, and `services:` lacks a `command:` override for `server /data`).

## Decision

1. **Control Plane vs. Execution Plane Separation:**
   - **Trusted Controller (`root`):** Owns `/etc/sei-runner/app.pem` (`0400 root:root`), `/opt/actions-runner` (immutable binaries, `0755 root:root`), and the `systemd` unit. Generates single-use Just-In-Time (JIT) runner configs directly from `/etc/sei-runner/app.pem` inside `ExecStartPre=+` (never exposed via `LoadCredential` to `gh-runner`) and performs full post-job cleanup (`ExecStopPost=+`).
   - **Unprivileged Execution User (`gh-runner`):** Runs `Runner.Listener` / `Runner.Worker` and Rootless Docker with zero `sudo` privileges, locked password, and no read access to `/etc/sei-runner` or `/home/amdci` (`0700`).
2. **Isolation Model for Phase 1 (and Upgrade Path):**
   - **Phase 1:** Two-user separation (`root` controller + `gh-runner` executor) + Rootless Docker + `--ephemeral` JIT + `ExecStopPost=+` full process kill (`pkill -KILL -u gh-runner`) and writable-state/container wipe between sequential jobs.
   - **Phase 2+ (Future):** Disposable per-job Proxmox VMs or Proxmox VM snapshot rollback (`qm rollback`) if public/untrusted fork PRs or multi-tenant workloads are onboarded.
3. **GitHub App Least Privilege:**
   - Repo-scoped GitHub App installed **only** on `seoprime90/intelligent-content-studio` with **Repository Administration: Read & Write** (the minimum permission required by `POST /repos/{owner}/{repo}/actions/runners/generate-jitconfig`). Zero access to Contents write, Secrets, or Environments.
4. **Runner Lifecycle (No Compromised-State Reuse):**
   - One sequential job at a time (`Concurrency = 1`).
   - Each unit run executes **one** ephemeral JIT job and exits.
   - `ExecStopPost=+` runs as `root` regardless of job exit status (including crashes/timeouts/cancellations) in **fail-closed** mode: it removes `/var/lib/sei-runner/home.clean` and arms `/run/sei-runner-state/cleanup.failed` (`0600 root:root`), stops Rootless Docker and `user@<uid>.service` (failing closed if either remains active), terminates all `gh-runner` processes and verifies zero remain via `pgrep`, wipes **all** `/home/gh-runner` contents (including dotfiles, user systemd units, `.ssh`, and Rootless Docker data) while preserving `/opt/actions-runner` and `/etc/sei-runner`, restores the root-owned `docker.service` user unit, restarts Rootless Docker and verifies both `systemctl --user is-active docker.service` and `docker info`, and only then writes `home.clean` and removes `cleanup.failed`. `ExecStartPre=+` refuses to start if `cleanup.failed` exists, and **automatically runs root-controlled recovery** if `home.clean` is missing (e.g., after a host reboot where `/run` was wiped) before disarming `home.clean` and issuing a JIT config.
5. **Network & Fork Boundary:**
   - Zero new inbound ports; `ufw` (IPv4 + IPv6) default-deny incoming, `22/tcp` preserved (pending PO approval).
   - Untrusted fork PRs remain strictly blocked from self-hosted runners.

## Consequences

- **Security:** `gh-runner` cannot access the GitHub App private key, `amdci` files, host `root`, or persist state across jobs. Remaining single-VM residual risk (shared kernel across sequential jobs) is mitigated by restricting the runner to a private repository with trusted collaborators and planning Proxmox VM-level disposability for Phase 2+.
- **CI Compatibility:** `.github/workflows/ci.yml` keeps `cgr.dev/chainguard/minio` step-based (or switches to a `services:`-compatible image only if verified) so health checks (`curl` from host), `server /data`, and `localhost:9000` remain 100% compatible.
