# ICPE Temporary Git Workflow & Governance Policy

This document defines the mandatory temporary Git workflow and compensating controls for `seoprime90/intelligent-content-studio` while [`RISK-GIT-001`](../operations/risk-register.md#risk-git-001) remains `Open`.

> [!WARNING]
> **Control Limitation Notice:** Because this private repository is hosted on GitHub Free, GitHub does not enforce server-side branch protection rules or rulesets on `main`. The rules below are **operational and procedural compensating controls** only. Neither this policy, repository agent instructions ([`AGENTS.md`](../../AGENTS.md)), nor local Git hooks technically enforce remote branch protection or block direct pushes, force pushes, or branch deletion on `origin/main`.

---

## 1. Mandatory Temporary Rules

While `main` lacks server-enforced GitHub branch protection, every human contributor and engineering/coding agent MUST follow all rules below:

1. **No direct pushes to `main`.** Never run `git push origin main` or commit directly onto `main`.
2. **Dedicated branches and Pull Requests are mandatory.** All code, configuration, CI, and documentation changes MUST be developed on a dedicated feature branch (e.g., `feature/<topic>`, `fix/<topic>`, `docs/<topic>`, `chore/<topic>`) branched from `origin/main` and submitted via a Pull Request targeting `main`.
3. **CI checks must pass before merge.** Both CI jobs defined in [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) — `Frontend Lint, Typecheck, Test & Build` and `Backend Lint, Mypy, Migrations & Pytest` — MUST succeed on the exact PR head commit prior to merge.
4. **Independent technical review is required.** Every Pull Request requires an explicit independent technical review covering security, architecture, and verification evidence before merge.
5. **Product Owner approval is mandatory before every merge.** No agent or automated workflow may merge a Pull Request without explicit Product Owner approval.
6. **Force pushes and history rewriting are strictly prohibited.** Never run `git push --force`, `git push --force-with-lease` against `main` or shared branches, never delete `main`, and never `rebase`, `amend`, or `squash` commits that have already been pushed (also required to preserve Lovable sync history per [`AGENTS.md`](../../AGENTS.md)).
7. **No production deployment without separate explicit authorization.** Merging a Pull Request to `main` does **not** authorize deployment; any production deployment requires separate explicit authorization from the Product Owner.

---

## 2. Standard Pull Request Flow

```bash
git fetch origin --prune
git checkout -b <type>/<short-topic> origin/main
# ... make scoped changes and run verification checks ...
git push -u origin <type>/<short-topic>
gh pr create --base main --head <type>/<short-topic>
```

Before requesting Product Owner merge approval on a Pull Request:

- Confirm working tree has no unintended modifications or credentials (`.env` remains untracked and ignored).
- Run relevant local checks (or documentation consistency checks for docs-only PRs) and verify GitHub Actions CI passes on the pushed commit.
- Obtain and record an independent technical review outcome.
- Leave the Pull Request **OPEN** until the Product Owner explicitly approves merging.
