# SEI Phase 1 — CI Runner Infrastructure Blueprint (`192.168.10.12`)

- **Status:** In Progress — Step A Complete (Rootless Docker & `gh-runner` Verified 2026-12-13)
- **Date:** 2026-12-13
- **Target Node:** `192.168.10.12` (Proxmox KVM)
- **Initial Consumer:** `seoprime90/intelligent-content-studio` (CI only; `.github/workflows/ci.yml`)
- **Related ADR:** [ADR-014](../adr/ADR-014-sei-phase1-runner-isolation-architecture.md)

---

## 1. VM Readiness & Pre-Install Verification

### Verified Facts (Preflight Completed 2026-12-13)
- **OS / Kernel:** Debian 13 (`trixie`), Linux `6.12.94+deb13-amd64`, KVM, `systemd 257 (257.13-1~deb13u1)`
- **Cgroup / Namespaces / AppArmor:** `cgroup2fs` active; `max_user_namespaces=31097`; `unprivileged_userns_clone=1`; `apparmor_restrict_unprivileged_userns` not present (`N/A`); `kernel.yama.ptrace_scope=0` (to be hardened to `1` during installation)
- **Compute / Memory / Disk:** 6 vCPU, 7.7 GiB RAM (7.3 GiB available), 4.1 GiB Swap, `/dev/sda2` 74 GiB (69 GiB free, 2% used), `/tmp` is `3.9G` `tmpfs`
- **Access & Ports:** SSH active on `22/tcp` (`0.0.0.0:22`, `[::]:22`), `amdci` password auth enabled, `sudo` available; no other listening ports
- **Runtime / Firewall:** Docker Engine `29.10.2` + `docker-ce-rootless-extras` installed from official Debian repo; rootful `docker.service`/`docker.socket` disabled; `gh-runner` created (locked password, non-overlapping `subuid/subgid` `200000:65536`, systemd lingering enabled); Rootless Docker running under `gh-runner` and verified with `docker info` + `hello-world`. `ufw` still inactive/not installed (pending Step B/firewall approval).
- **Subuid/Subgid:** `amdci:100000:65536` already allocated — `gh-runner` MUST use a non-overlapping range (`200000:65536`)
- **Isolation:** Separate from `icpe-staging` (`172.28.0.0/24`) and `icpe-prod` (`172.29.0.0/24`)

---

## 2. Threat Model & Job Isolation Analysis

### What Workflow Code Running as `gh-runner` Can/Cannot Access
Even if `ci.yml` uses `container:`, a collaborator with PR branch access can edit `.github/workflows/ci.yml` to run steps directly on the host as `gh-runner`. Therefore, the threat model **must assume arbitrary code execution as `gh-runner`**:

| Asset | Accessible to `gh-runner`? | Mitigation & Trust Boundary |
| --- | --- | --- |
| **Rootless Docker socket** (`/run/user/<uid>/docker.sock`) | **Yes** (owned by `gh-runner`) | Daemon runs unprivileged in `gh-runner` userns (no host `root`, no `CAP_SYS_ADMIN` on host). Never run root Docker. |
| **GitHub App private key / registration credentials** | **No** | Owned by `root` (`/etc/sei-runner/app.pem`, `0400`). `gh-runner` only receives a single-use `jitconfig` consumed at startup. |
| **Other runner processes** | **No** | `Concurrency = 1` (single job on VM). Set `kernel.yama.ptrace_scope=1` so sibling processes cannot `ptrace` each other. |
| **Persistent workspace / `~/.docker` / `~/.bashrc`** | **No** (across jobs) | `ExecStopPost=+` (runs as `root`) kills all `gh-runner` processes and wipes `/home/gh-runner` writable state after every job. |
| **Host user credentials (`/home/amdci`, `/root`)** | **No** | Enforce `chmod 700 /home/amdci`, zero `sudo` for `gh-runner`, zero staging/prod credentials on VM. |

### Architecture Comparison

| Option | Isolation Boundary | Overhead / Complexity | Phase 1 Verdict |
| --- | --- | --- | --- |
| **Disposable per-job Proxmox VM** | Hypervisor (strongest; zero host persistence) | High (Proxmox API orchestrator + 30–60s boot/job) | **Phase 2+** (recommended if fork PRs or multi-tenant) |
| **Disposable VM snapshot rollback (`qm rollback`)** | Hypervisor | Medium-High (requires Proxmox host-side controller) | **Phase 2+** |
| **Two-user separation (`root` controller + `gh-runner` Rootless Docker + `ExecStopPost=+` wipe)** | OS user + userns + full post-job reset | Low (fits single 7.7 GiB VM, zero Proxmox API needed) | **Recommended for Phase 1** (private repo, trusted collaborators only) |
| **Kata / Firecracker nested KVM** | Nested microVM | High (nested KVM tuning on 7.7 GiB RAM) | **Not recommended** |

---

## 3. GitHub App & Credential Trust Boundary

- **Minimum Repository Permission:** **Administration: Read & Write** scoped **only** to `seoprime90/intelligent-content-studio` (required by `POST /repos/seoprime90/intelligent-content-studio/actions/runners/generate-jitconfig`). No Contents write, Secrets, or Environments permissions.
- **Trust Boundary & JIT File Handling:**
  1. **Trusted Controller (`root`):** `sei-jit-gen.sh` runs as `root` via `ExecStartPre=+/usr/local/sbin/sei-jit-gen.sh` and reads `/etc/sei-runner/app.pem` (`0400 root:root` in `/etc/sei-runner` `0700 root:root`) directly — **never** passed via `LoadCredential` to `gh-runner`. It signs a 10-minute JWT, exchanges it for a short-lived installation token (never persisted to disk), calls `generate-jitconfig`, writes the single-use `encoded_jit_config` to `/run/sei-runner/jitconfig` (`RuntimeDirectory=sei-runner`, `tmpfs` RAM-only, `0440 root:gh-runner`), and exits.
  2. **Untrusted Execution (`gh-runner`):** `ExecStart` runs `/opt/actions-runner/run.sh --jitconfig "$(cat /run/sei-runner/jitconfig)"` as `gh-runner`. Runner binaries in `/opt/actions-runner` are `0755 root:root` (read-only to `gh-runner`). Because `/run/sei-runner` is on `tmpfs`, nothing survives a host reboot.

---

## 4. Runner Lifecycle (Zero Compromised-State Reuse)

`Restart=always` **without** root-enforced teardown is unsafe because a compromised job could leave background processes or poisoned files in `/home/gh-runner`. The corrected lifecycle:

1. **Pre-Start (`ExecStartPre=+`, as `root`):** Verify clean `/home/gh-runner`, generate single-use `jitconfig` in `/run/sei-runner/jitconfig`.
2. **Execution (`ExecStart`, as `gh-runner`):** `run.sh --jitconfig` connects, runs **exactly one** job (`--ephemeral` behavior is built into JIT config), and exits.
3. **Mandatory Fail-Closed Teardown (`ExecStopPost=+`, as `root` — runs on success, failure, cancellation, timeout, or SIGTERM):**
   - Arm `/run/sei-runner-state/cleanup.failed` (`0600 root:root` outside `RuntimeDirectory=sei-runner` so it persists across `systemd` restarts) at the start of teardown.
   - `shred -u /run/sei-runner/jitconfig` (credential cleanup).
   - Stop Rootless Docker (`docker.service`, `docker.socket`) and verify `docker.service` is inactive; stop `user@<uid>.service` and `pkill -KILL -u gh-runner`, verifying zero `gh-runner` processes remain via `pgrep`. Any failure aborts wipe and preserves `cleanup.failed`.
   - Wipe **100%** of `/home/gh-runner` (including all hidden files, `.bashrc`, `.ssh`, `.config/systemd/user`, and `.local/share/docker`) and `/tmp` files owned by `gh-runner`, while preserving `/opt/actions-runner` and `/etc/sei-runner`.
   - Recreate clean `_work`/`_diag` skeleton, restore `docker.service` user unit from `/etc/sei-runner/gh-runner-docker.service`, restart Rootless Docker cleanly, and remove `cleanup.failed` **only** after all steps succeed.
   - `ExecStartPre=+` (`sei-jit-gen.sh`) refuses to generate a JIT config while `cleanup.failed` exists; `systemd` hits `StartLimitBurst=5` and halts safely until operator recovery.
4. **Restart Policy:** `Restart=always`, `RestartSec=5s`, `StartLimitIntervalSec=300`, `StartLimitBurst=5` (prevents tight crash loops if GitHub API is unreachable).
5. **Cancellation, Failure & Reboot Behavior:**
   - *Cancellation / Failure:* `TimeoutStopSec=60s` + `KillMode=control-group` stops the runner; `ExecStopPost=+` runs unconditionally to kill all `gh-runner` processes, delete `jitconfig`, and wipe workspace/containers before any restart.
   - *Reboot:* `/run/sei-runner` (`tmpfs`) is cleared by the kernel on reboot; `ExecStartPre=+` runs a clean-state check/wipe of `/home/gh-runner` before generating a fresh JIT config.
6. **VM Recycling:** Weekly/monthly Proxmox snapshot rollback or clean VM rebuild recommended as defense-in-depth.

---

## 5. Resource Allocation & Concurrency Policy

- **Concurrency:** **1 active runner** on `192.168.10.12` (`frontend` and `backend` run sequentially; peak RAM ~4.5–5.0 GiB on 7.7 GiB host).
- **Systemd Limits:** `MemoryHigh=5G`, `MemoryMax=6G`, `CPUQuota=500%`, `TasksMax=2048`.
- **Service Container Limits:** Postgres `--memory=1g --cpus=1.5`, Redis `--memory=256m --cpus=0.5`, MinIO `--memory=512m --cpus=0.5`.
- **Disk Hygiene:** Post-job full wipe of `_work` and Rootless Docker storage keeps ~69 GiB free space stable; `journald` capped at `SystemMaxUse=500M`.

---

## 6. Firewall & Network Requirements (Do Not Enable Without PO Approval)

- **IPv4 & IPv6:** When `ufw` is approved and enabled, set `IPV6=yes` in `/etc/default/ufw`, `ufw default deny incoming`, `ufw default allow outgoing`, and `ufw allow 22/tcp`.
- **Proxmox Assumption:** Do not rely on Proxmox datacenter/host firewall rules; enforce host-level `ufw` for both IPv4 and IPv6.
- **Preserved Access:** SSH port `22/tcp` (`amdci` password auth) remains unchanged.
- **Required Outbound (`443/tcp` HTTPS):** `github.com`, `api.github.com`, `*.actions.githubusercontent.com`, `ghcr.io`, `docker.io`, `cgr.dev`, `registry.npmjs.org`, `pypi.org`, `files.pythonhosted.org`, `deb.debian.org`, plus DNS (`53`) and NTP (`123`).

---

## 7. CI Workflow Compatibility Analysis (`.github/workflows/ci.yml`)

Inspection of [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) identified two critical details regarding MinIO:
1. **Distroless Chainguard Image:** `cgr.dev/chainguard/minio@sha256:a297e7c5...` has **no `/bin/sh` and no `curl`**. Therefore, a Docker `--health-cmd "curl ..."` inside the container will fail.
2. **GitHub Actions `services:` Limitations:** `services:` supports `image`, `env`, `ports`, `options`, and `volumes`, but **no `command:` field** to pass `server /data`.
3. **Rootless Docker `services:` Behavior:** When `actions/runner` runs on Rootless Docker (`DOCKER_HOST=unix:///run/user/<uid>/docker.sock`), `services:` containers (`postgres:17-alpine`, `redis:7-alpine`) bind their mapped `ports:` (`5432`, `6379`) on the rootless network namespace (`localhost`), which remains reachable at `localhost:5432` and `localhost:6379` for host-level `uv run` steps.
4. **Trusted Workflow Routing (Fork PR Protection):** In `.github/workflows/ci.yml`, route trusted repo events/PRs to the self-hosted runner and fall back untrusted/fork PRs to GitHub-hosted `ubuntu-latest`:
   ```yaml
   runs-on: ${{ (github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) && fromJSON('["self-hosted", "linux", "x64", "sei-phase1"]') || 'ubuntu-latest' }}
   ```
5. **Recommendation:** Keep MinIO as the existing `docker run -d ... cgr.dev/chainguard/minio@... server /data` step + host-side `curl` health check in Phase 1 (only adding resource limits `--memory=512m --cpus=0.5` and the `runs-on` expression above). This preserves 100% compatibility with health checks, `MINIO_ENDPOINT=localhost:9000`, credentials, and `pytest`.

---

## 8. Implementation Sequence & Rollback Plan

### Sequence (All Host/GitHub Steps Require Explicit PO Approval)
1. Run read-only kernel/AppArmor/cgroup/firewall inspection on `192.168.10.12`.
2. Create `gh-runner` (locked password, no `sudo`), `chmod 700 /home/amdci`, set `kernel.yama.ptrace_scope=1`.
3. Install Rootless Docker + `uidmap` + `slirp4netns` + `AppArmor` profile for `rootlesskit` (if needed).
4. Install immutable runner binaries in `/opt/actions-runner` (`root:root`), create `/etc/sei-runner/app.pem` (`0400 root:root`), and configure `sei-actions-runner.service` with `ExecStartPre=+` (JIT) and `ExecStopPost=+` (kill + wipe).
5. Enable `ufw` (IPv4 + IPv6, `22/tcp` only).
6. Open dedicated branch & PR updating only `.github/workflows/ci.yml` (`runs-on` + fork PR guard) and validate both jobs.

### Rollback
- **Workflow:** Revert `.github/workflows/ci.yml` PR (`runs-on: ubuntu-latest`).
- **Host:** `sudo systemctl disable --now sei-actions-runner.service`, `sudo pkill -KILL -u gh-runner`, remove runner from GitHub repo settings.
