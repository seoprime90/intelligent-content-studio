<!-- LOVABLE:BEGIN -->
> [!IMPORTANT]
> This project is connected to [Lovable](https://lovable.dev). Avoid rewriting
> published git history — force pushing, or rebasing/amending/squashing commits
> that are already pushed — as it rewrites history on Lovable's side and the
> user will likely lose their project history.
>
> Commits you push to the connected branch sync back to Lovable and show up in
> the editor, so keep the branch in a working state.

## What Lovable manages

Rules outside this block are the project's own. Change the pieces below in
Lovable, not by hand. With the [Lovable MCP](https://mcp.lovable.dev)
connected, `send_message` asks Lovable to do it; otherwise ask the user to
use the editor.

- **Database.** Do not add or edit `supabase/migrations/` or `drizzle/`.
  Ask Lovable to change the schema.
- **Generated files.** Do not edit a file whose header says it is automatically
  generated.
- **AI gateway.** Keep model calls on Lovable's gateway, and keep
  `LOVABLE_API_KEY` out of browser code.
- **Connectors.** Lovable provides native connectors. `list_connectors` shows
  which are enabled; `add_connector` only returns the dashboard link. When a
  connector is enabled, calls go through the connector gateway and need
  `LOVABLE_API_KEY`. When Lovable does not provide one, users can bring their
  own key and store it in Secrets.
- **Secrets.** Lovable manages them. Do not put secret values in the repo.
<!-- LOVABLE:END -->

## Project rules
- Business logic, auth and data live in the external FastAPI backend; the frontend holds no secrets and no Lovable Cloud — keeps one source of truth.
- Mock data lives only in `src/mocks/` and must be visibly labelled with `DemoBadge` in the UI — prevents mistaking demo values for live data.
- Domain types in `src/types/domain.ts` carry `tenantId` — keeps future API multi-tenant.
- UI is Persian RTL by default; use logical spacing (`ps/pe/start/end`) not left/right — keeps RTL correct.
- Feature UI goes in `src/features/<name>/`, shared pieces in `src/components/common/`, nav in `src/config/navigation.ts`.
- Keyword Intelligence routes share active-site state via `SiteProvider` in the `/keywords` layout — one site context for all KI pages; it is UI state, not access control.
- Keyword Intelligence page data lives in `KiDataProvider`, a reducer store keyed by `siteId` with pure reducers in `src/features/keywords/ki/kiReducers.ts` — edits never cross sites and stay unit-testable.
- External Python 3.13+ FastAPI backend lives in `backend/` (`src/icpe/`, Alembic migrations in `backend/alembic/`). Never add `supabase/migrations/` or `drizzle/`, and never store secrets or credentials in the frontend.
- `src/lib/api/icpeClient.ts` connects Keyword Intelligence to FastAPI when `/api/v1/health` is reachable; otherwise `SiteProvider` falls back to `DemoBadge`-labelled mock data.

## Engineering Environment & Agent Roles
- **Authoritative Source Control:** GitHub (`https://github.com/seoprime90/intelligent-content-studio`, remote `origin`) is the **sole** daily source-control platform. Forgejo and the remote SEI infrastructure are retired from active development workflows; historical ADRs and operational logs referencing them are retained for audit history only.
- **Primary Workstation:** Debian 13 Desktop (`amdusr`) hosts local development services (PostgreSQL, Redis, MinIO via `docker-compose.dev.yml`) and the unprivileged GitHub Actions self-hosted runner (`debian13-desktop`, ID `247`, user `github-runner`, without `sudo` or rootful `/var/run/docker.sock` access).
- **Antigravity:** Engineering Manager, Architect, work coordinator, independent reviewer, and infrastructure/documentation coordinator.
- **Codex:** Principal Software Engineer responsible for backend/frontend implementation, Docker Compose and CI workflow updates, testing, debugging, and technical documentation changes.
- **Parallel Work Isolation:** Assign one owner per task. Parallel work MUST use separate branches in isolated Git worktrees; never edit the same shared file concurrently or overwrite uncommitted worktrees.

## Git governance (compensating controls — `RISK-GIT-001`)
- Follow the mandatory Git workflow in `docs/development/git-workflow.md` (`RISK-GIT-001` in `docs/operations/risk-register.md`): use dedicated branches from `origin/main`, open Pull Requests targeting `main`, require passing CI and independent technical review, and obtain explicit Product Owner approval before merging.
- Never push directly to `main`, force-push, rewrite published history, or deploy to production without separate explicit authorization.
- **High-risk boundary:** destructive or irreversible operations, deleting repositories/branches/volumes/databases/backups, production deployments, security/permission changes, credential revocation or sensitive secret access, major architecture changes, network exposure changes, or actions risking data loss/service disruption require explicit Product Owner authorization.
- **Limitation:** These instructions, operational workflows, and any local Git hooks are compensating controls only; they do not technically enforce remote GitHub branch protection on `main` until a GitHub Ruleset/Branch Protection rule is enabled.
