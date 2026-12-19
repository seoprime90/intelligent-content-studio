# ICPE Git Workflow & Governance Policy

This document defines the mandatory Git workflow, engineering environment conventions, and compensating controls for `seoprime90/intelligent-content-studio` while [`RISK-GIT-001`](../operations/risk-register.md#risk-git-001) remains `Open`.

> [!WARNING]
> **Control Limitation Notice:** Until server-side GitHub Branch Protection / Rulesets are enabled on `main` (`HTTP 404: Branch not protected` at last check), the rules below are **operational and procedural compensating controls** only. Neither this policy, [`AGENTS.md`](../../AGENTS.md), nor local Git hooks technically enforce remote branch protection or block direct pushes, force pushes, or branch deletion on `origin/main`.

---

## 1. Platform & Environment Baseline

- **Sole daily Git platform:** GitHub (`origin`: `https://github.com/seoprime90/intelligent-content-studio.git`). Do **not** configure or sync active development branches through Forgejo.
- **Primary development environment:** Debian 13 Desktop (`amdusr`) running local PostgreSQL, Redis, and MinIO via `docker-compose.dev.yml`.
- **CI runner transition:** Target runner is the unprivileged Debian 13 self-hosted runner (`debian13-desktop`, ID `247`, user `github-runner`, without `sudo` or rootful `/var/run/docker.sock` access). Remote SEI ephemeral runner infrastructure (`sei-ephemeral`) is scheduled for retirement; historical ADRs ([ADR-015](../adr/ADR-015-generalized-sei-pr-ci-and-status-reporting.md), [ADR-016](../adr/ADR-016-sei-release-images-cost-reduction-and-phase2-vm-roadmap.md)) are preserved strictly as project history.
- **Agent roles:**
  - **Antigravity:** Engineering Manager, Principal Architect, coordination, independent review, and documentation/infrastructure oversight.
  - **Codex:** Principal Software Engineer for backend/frontend implementation, tests, Docker Compose, CI workflow updates, and technical documentation.
- **Isolation:** One owner per task. Parallel agents must work in separate branches and isolated Git worktrees.

---

## 2. Mandatory Rules

Every human contributor and engineering agent MUST follow all rules below:

1. **No direct pushes to `main`.** Never run `git push origin main` or commit directly onto `main`.
2. **Dedicated branches and Pull Requests are mandatory.** All code, configuration, CI, and documentation changes MUST be developed on a dedicated branch (e.g., `feature/<topic>`, `fix/<topic>`, `docs/<topic>`, `chore/<topic>`) branched from `origin/main` in a clean worktree and submitted via a Pull Request targeting `main`.
3. **CI checks and local verification must be reviewed before merge.** Run relevant local checks (`ruff`, `mypy`, `pytest` for backend; `vitest`, `lint`, `tsc`, `build` for frontend; link/consistency checks for docs) and verify genuine GitHub Actions CI status on the exact PR head commit prior to merge. Do **not** treat queued, skipped, or retired-infrastructure checks as verified without explicit Product Owner acknowledgement. Never execute untrusted fork `pull_request` code on the persistent Debian runner.
4. **Independent technical review is required.** Every Pull Request requires an explicit independent technical review covering security, architecture, and verification evidence before merge.
5. **Product Owner merge authority.** The Product Owner retains final approval authority over merges to `main`, architecture changes, and repository governance changes.
6. **Force pushes and history rewriting are strictly prohibited.** Never force-push, delete `main`, or rewrite published commits by rebasing, amending, or squashing commits that have already been pushed (also required to preserve Lovable sync history per [`AGENTS.md`](../../AGENTS.md)).
7. **No production deployment without separate explicit authorization.** Merging a Pull Request to `main` does **not** authorize deployment; any production deployment requires separate explicit authorization from the Product Owner.
8. **High-risk actions require separate authorization.** Destructive or irreversible operations, deleting repositories/branches/volumes/databases/backups, security/permission changes, credential revocation or sensitive secret access, major architecture changes, network exposure changes, and actions risking data loss or service disruption require explicit Product Owner authorization.

---

## 3. Standard Pull Request Flow

```bash
git fetch origin --prune
git worktree add -b <type>/<short-topic> ../wt-<short-topic> origin/main
# ... make scoped changes and run verification checks ...
git push -u origin <type>/<short-topic>
gh pr create --base main --head <type>/<short-topic>
```

Before merging a Pull Request, the reviewer/agent must:

- Confirm the working tree has no unintended modifications or credentials (`.env` remains untracked and ignored).
- Run relevant local checks (or documentation/link consistency checks for docs-only PRs) and verify GitHub Actions CI on the exact pushed commit.
- Record an independent technical review outcome and obtain explicit Product Owner approval.
- Merge using a non-destructive merge strategy and verify the resulting GitHub state.
- Keep production deployment separate; a merge is never deployment authorization.
