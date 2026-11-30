# ICPE Antigravity AI Engineering Environment

This document describes the Antigravity IDE / CLI (`agy`) engineering setup for the **Intelligent Content Production Engine (ICPE)** repository, including extensions, MCP servers, project skills, safe Playwright testing workflows, and credential security policies.

---

## 1. Environment Requirements

Verified workstation baseline (Debian GNU/Linux 13 `trixie`):

| Component | Verified Version / Tool | Purpose |
| --- | --- | --- |
| Antigravity IDE / CLI | Antigravity IDE `1.107.0`, `agy` `1.5.16` | AI-first editor and CLI agent |
| Node.js & npm | Node `v20.19.2`, npm `9.2.0` | Frontend toolchain (`vite`, `vitest`, `eslint`, `prettier`) and Node MCP servers |
| Python & uv | Python `3.13.5` (system), `uv` `0.12.15` | FastAPI backend (`backend/.venv`) and Python MCP servers (`uvx`) |
| Docker & Compose | Docker `29.10.0`, Compose `v5.8.0` | Local PostgreSQL 17 (`5433`) and Redis 7 (`6380`) via `docker-compose.dev.yml` |
| Git & GitHub CLI | Git `2.47.3`, `gh` CLI | Version control and authenticated GitHub access |
| Browser Runtime | Playwright Chromium (`~/.cache/ms-playwright`) | Headless browser automation & E2E verification |

---

## 2. Installed Antigravity IDE Extensions

Antigravity IDE resolves extensions from OpenVSX (`https://open-vsx.org/vscode/gallery`).

| Category | Extension ID | Notes |
| --- | --- | --- |
| Python | `ms-python.python`, `ms-python.debugpy`, `ms-python.vscode-python-envs` | Core Python runtime & debugging |
| Python Types | `detachhead.basedpyright` | Open-source Pyright/Pylance-compatible language server (`ms-python.vscode-pylance` is unavailable on OpenVSX) |
| Python Lint/Format | `charliermarsh.ruff` | Matches `backend/pyproject.toml` Ruff rules |
| Frontend Lint/Format | `dbaeumer.vscode-eslint`, `esbenp.prettier-vscode` | Matches `eslint.config.js` and `.prettierrc` |
| Tailwind CSS | `bradlc.vscode-tailwindcss` | Tailwind CSS v4 IntelliSense |
| Engineering & Testing | `eamodio.gitlens`, `ms-azuretools.vscode-docker`, `ms-azuretools.vscode-containers`, `redhat.vscode-yaml`, `ms-playwright.playwright` | Git diagnostics, container tooling, YAML validation, Playwright test runner |

---

## 3. MCP Servers & Existing Integrations

Project-scoped MCP definitions live in [`.agents/mcp_config.json`](../../.agents/mcp_config.json) (loaded automatically by Antigravity IDE and `agy` CLI for this workspace). Global plugin integrations reside in `~/.gemini/config/plugins/`.

### Configured Workspace MCP Servers

| Server | Transport | Purpose | Security & Auth |
| --- | --- | --- | --- |
| `context7` | Streamable HTTP (`https://mcp.context7.com/mcp`) | Current documentation for React, TanStack, Tailwind, FastAPI, SQLAlchemy, Pydantic | Read-only public docs; never send secrets in queries |
| `playwright` | Stdio (`npx -y @playwright/mcp@latest --browser chromium --headless`) | Local frontend inspection, console errors, navigation, forms, API checks, screenshots | Workspace-restricted file access by default (`file://` blocked); test accounts only |
| `postgres` | Stdio (`mcp-alchemy` via `uvx --python /usr/bin/python3.13 --with psycopg2-binary mcp-alchemy`) | Inspecting `icpe_dev` tables, foreign keys, and read-only diagnostic queries | Connects via `ICPE_MCP_DB_URL` from `.env` using `icpe_mcp_readonly` (`default_transaction_read_only = ON`) |

### Preserved & Plugin-Provided Integrations

- **Google Developer Knowledge:** Provided by the installed Antigravity `google-developer-knowledge` plugin (`~/.gemini/config/plugins/google-developer-knowledge/mcp_config.json`, server `knowledge` at `https://developerknowledge.googleapis.com/mcp` with `authProviderType: "google_credentials"` — requires ADC setup; see Section 7). Not duplicated in `.agents/mcp_config.json`.
- **GitHub:** Authenticated via `gh` CLI (`gh auth status`). No duplicate GitHub MCP server added.
- **WordPress:** Managed by the installed Antigravity `wordpress` plugin (`~/.gemini/config/plugins/wordpress/mcp_config.json` -> `https://public-api.wordpress.com/wpcom/v2/mcp/v1`) and global `@automattic/mcp-wordpress-remote`. Do **not** publish, edit, or delete WordPress content without explicit authorization.
- **n8n:** No active local n8n instance is configured yet. When an n8n instance is deployed, connect the official Marketplace `n8n` plugin (`antigravity-plugins-partners/plugin/n8n-skills`) or configure a project-local webhook/MCP entry using environment-provided credentials.
- **Docker:** No unrestricted Docker MCP (`mcp-server-docker` / `/var/run/docker.sock`) is enabled in Antigravity.

---

## 4. Project Skills (`.agents/skills/`)

Project-level skills follow progressive disclosure (`SKILL.md` metadata + focused procedures + links to `docs/`):

- `.agents/skills/icpe-architecture/SKILL.md` — Frontend/backend boundaries, Live vs. Demo mode, tenant rules.
- `.agents/skills/fastapi-engineering/SKILL.md` — FastAPI v1 routers, Pydantic v2 schemas, `CredentialVault`, `pytest`/`mypy`/`ruff`.
- `.agents/skills/postgresql-engineering/SKILL.md` — SQLAlchemy 2.0 async models, Alembic migrations, least-privilege PG MCP.
- `.agents/skills/wordpress-integration/SKILL.md` — Read-only WP REST v2 & Rank Math extraction, test-site safeguards.
- `.agents/skills/seo-intelligence/SKILL.md` — GSC sync, keyword mapping invariants, intent, clustering/undo, opportunity scoring.
- `.agents/skills/ai-provider-engineering/SKILL.md` — Capability-based routing, TypeSafe Jev, fallback/circuit breakers, cost tracking.

---

## 5. Development, Testing & Browser Workflow

### Infrastructure & Migrations

```bash
# Start PostgreSQL 17 (port 5433) and Redis 7 (port 6380)
docker compose -f docker-compose.dev.yml up -d
docker compose -f docker-compose.dev.yml ps

# Apply Alembic migrations
cd backend
uv sync --dev
uv run alembic upgrade head
```

### Backend Checks & Dev Server

```bash
cd backend
uv run ruff check src tests
uv run mypy src
uv run pytest
uv run uvicorn icpe.main:app --app-dir src --reload --port 8000
```

### Frontend Checks & Dev Server

```bash
npm run lint
npx tsc --noEmit
npm test
npm run build
npm run dev
```

### Safe Playwright Browser & E2E Workflow

1. Ensure local dev infrastructure (`docker compose -f docker-compose.dev.yml up -d`), FastAPI (`http://localhost:8000`), and Vite (`http://localhost:3000`) are running.
2. Using the `playwright` MCP server (or Playwright scripts):
   - Navigate to `http://localhost:3000/keywords` and `http://localhost:3000/integrations`.
   - Inspect console errors (`browser_console_messages` with `onlyErrors: true`).
   - Verify `/api/v1/health` and API calls (`browser_network_requests`) confirm **Live Mode** (no `DemoBadge` fallback when DB is healthy).
   - Test navigation and forms using test tenant (`tenant-demo-001`) and test site/WordPress sandbox credentials only.
   - Capture screenshots with a relative workspace path (e.g., `.playwright-mcp/verify.png`, which is gitignored; absolute paths outside the workspace are blocked by default).
3. Never run destructive actions against production sites or publish/delete WordPress content without explicit user approval.

---

## 6. Verifying MCP Connectivity

- **In Antigravity IDE:** Open `... > MCP Servers > Manage MCP Servers` and verify green status for `context7`, `playwright`, `postgres`, and the plugin-provided `knowledge` (`google-developer-knowledge`) server.
- **Context7 (HTTP):**
  ```bash
  curl -sS -X POST https://mcp.context7.com/mcp \
    -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
    -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"check","version":"1.0"}}}'
  ```
- **PostgreSQL MCP (stdio + read-only check):**
  Verify `.env` contains `ICPE_MCP_DB_URL` pointing to `icpe_mcp_readonly@localhost:5433/icpe_dev`, then confirm write statements fail:
  ```bash
  set -a && . ./.env && set +a
  docker exec -i icpe-dev-postgres psql "$ICPE_MCP_DB_URL" -c "SHOW transaction_read_only;"
  ```
- **Playwright MCP:**
  ```bash
  npx -y @playwright/mcp@latest --browser chromium --headless --help
  ```

---

## 7. Credential Management & Security Rules

1. **Never commit secrets:** Keep `.env` untracked (enforced by `.gitignore`). Only `.env.example` with empty secret placeholders belongs in Git.
2. **No secrets in `.agents/mcp_config.json`:** `postgres` loads `ICPE_MCP_DB_URL` from `.env` at launch; `google-developer-knowledge` uses Antigravity's built-in `google_credentials` (ADC) provider rather than hardcoded keys.
3. **PostgreSQL least privilege:**
   - Default MCP role is `icpe_mcp_readonly` (`NOSUPERUSER`, `SELECT` only, `default_transaction_read_only = ON`, `statement_timeout = '10s'`).
   - A separate `icpe_mcp_dev_rw` role exists with `NOLOGIN` by default. Enable it only for an explicitly authorized local development session (`ALTER ROLE icpe_mcp_dev_rw WITH LOGIN PASSWORD '...';`) and revert to `icpe_mcp_readonly` afterward.
   - Never connect any MCP server to staging or production databases.
4. **Google Developer Knowledge authentication:**
   - Install `gcloud` CLI and run `gcloud auth application-default login` + `gcloud auth application-default set-quota-project <PROJECT_ID>` (or configure a restricted `X-Goog-Api-Key` via `~/.gemini/config/mcp_config.json` locally outside Git).
5. **WordPress MCP / Test Site:**
   - Authenticate the `wordpress` plugin in Antigravity Customizations UI if using WordPress.com MCP, or supply test-only Application Password credentials in `.env` / `/keywords/sites`.

---

## 8. Troubleshooting

- **`postgres` MCP fails with `Set ICPE_MCP_DB_URL in .env`:** Ensure `.env` exists in the repo root and defines `ICPE_MCP_DB_URL=postgresql://icpe_mcp_readonly:<password>@localhost:5433/icpe_dev`, and that `icpe-dev-postgres` is running (`docker compose -f docker-compose.dev.yml up -d`).
- **Python `uvx` dependency conflicts with `postgres-mcp`:** Use the configured `mcp-alchemy` command pinned to `/usr/bin/python3.13` (`--python /usr/bin/python3.13 --with psycopg2-binary`), which avoids Python 3.14 / `pglast` wheel mismatches.
- **`playwright` MCP cannot launch Chromium:** Run `npx -y playwright install chromium` as the local user (`~/.cache/ms-playwright`) and keep `--headless` enabled in headless terminal/SSH sessions.
- **`google-developer-knowledge` returns `401` / `403`:** ADC is not configured yet or the Developer Knowledge API (`developerknowledge.googleapis.com`) is not enabled on the quota project. Run `gcloud auth application-default login` or configure a restricted API key in your local user config.
- **Port conflicts (`3000`, `8000`, `5433`, `6380`):** Check active listeners with `ss -tlnp` and override `POSTGRES_PORT` / `REDIS_PORT` / `ICPE_API_PORT` in `.env` if needed.
