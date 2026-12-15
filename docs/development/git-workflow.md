# ICPE Temporary Git Workflow & Governance Policy

This document defines the mandatory temporary Git workflow and compensating controls for `seoprime90/intelligent-content-studio` while [`RISK-GIT-001`](../operations/risk-register.md#risk-git-001) remains `Open`.

> [!WARNING]
> **Control Limitation Notice:** Because this private repository is hosted on GitHub Free, GitHub does not enforce server-side branch protection rules or rulesets on `main`. The rules below are **operational and procedural compensating controls** only. Neither this policy, repository agent instructions ([`AGENTS.md`](../../AGENTS.md)), nor local Git hooks technically enforce remote branch protection or block direct pushes, force pushes, or branch deletion on `origin/main`.

---

## 1. Mandatory Temporary Rules

While `main` lacks server-enforced GitHub branch protection, every human contributor and engineering/coding agent MUST follow all rules below:

1. **No direct pushes to `main`.** Never run `git push origin main` or commit directly onto `main`.
2. **Dedicated branches and Pull Requests are mandatory.** All code, configuration, CI, and documentation changes MUST be developed on a dedicated feature branch (e.g., `feature/<topic>`, `fix/<topic>`, `docs/<topic>`, `chore/<topic>`) branched from `origin/main` and submitted via a Pull Request targeting `main`.
3. **CI checks must pass before merge.** Both SEI validation suites — [`.github/workflows/sei-backend-ci.yml`](../../.github/workflows/sei-backend-ci.yml) (`SEI Backend CI`) and [`.github/workflows/sei-frontend-ci.yml`](../../.github/workflows/sei-frontend-ci.yml) (`SEI Frontend CI`) — and the trusted [`.github/workflows/sei-pr-status-reporter.yml`](../../.github/workflows/sei-pr-status-reporter.yml) commit statuses (`SEI / Backend`, `SEI / Frontend`, `SEI / Validation`) MUST succeed on the exact PR head commit prior to merge (see [ADR-015](../adr/ADR-015-generalized-sei-pr-ci-and-status-reporting.md)). [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) remains available via `workflow_dispatch` for manual GitHub-hosted validation when hosted runners are available.
4. **Independent technical review is required.** Every Pull Request requires an explicit independent technical review covering security, architecture, and verification evidence before merge.
5. **Standing Product Owner delegation.** The Product Owner has delegated routine GitHub operations, PR review and merge, and repository maintenance to the Engineering Manager and authorized engineering agents. Per-PR Product Owner approval is not required. This delegation does not authorize production deployment or high-risk/destructive operations.
6. **Force pushes and history rewriting are strictly prohibited.** Never force-push, delete `main`, or rewrite published commits by rebasing, amending, or squashing commits that have already been pushed (also required to preserve Lovable sync history per [`AGENTS.md`](../../AGENTS.md)).
7. **No production deployment without separate explicit authorization.** Merging a Pull Request to `main` does **not** authorize deployment; any production deployment requires separate explicit authorization from the Product Owner.
8. **High-risk actions require separate authorization.** Destructive or irreversible operations, security/permission changes, sensitive secret access, major architecture changes, network exposure changes, cost-limit changes, and actions risking data loss or service disruption require explicit Product Owner authorization.

---

## 2. Standard Pull Request Flow

```bash
git fetch origin --prune
git checkout -b <type>/<short-topic> origin/main
# ... make scoped changes and run verification checks ...
git push -u origin <type>/<short-topic>
gh pr create --base main --head <type>/<short-topic>
```

Before merging a Pull Request, the Engineering Manager / authorized agent must:

- Confirm the working tree has no unintended modifications or credentials (`.env` remains untracked and ignored).
- Run relevant local checks (or documentation consistency checks for docs-only PRs) and verify GitHub Actions CI passes on the exact pushed commit.
- Record an independent technical review outcome.
- Merge using a non-destructive merge strategy and verify the resulting GitHub state.
- Keep production deployment separate; a merge is never deployment authorization.
