# ICPE Worker Runtime & Operations Guide (CP07-PR0)

## 1. CLI Entrypoint

`icpe` (`backend/src/icpe/cli.py`, registered via `[project.scripts] icpe = "icpe.cli:main"`) provides the unified worker runtime CLI:

```bash
cd backend
uv run icpe worker run wp-sync
uv run icpe worker run wp-media-sync
uv run icpe worker run media-process
uv run icpe worker run media-retention --poll-interval 300
uv run icpe worker run workflow-coordinator
```

For **local development and testing only** (`ICPE_ENV` in `development` or `test`), all five workers can run under one supervisor:

```bash
uv run icpe worker run all
```

Running `all` when `ICPE_ENV=production` or `ICPE_ENV=staging` is rejected with exit code `2`; production deployments must run independent worker processes/containers.

## 2. Health & Readiness Probes

Each worker exposes a loopback HTTP probe server (`127.0.0.1:8081` by default, configurable via `--health-host` and `--health-port`; pass `--health-port -1` to disable):

- `GET /livez` — `200 OK` while the event loop is healthy; `503 Service Unavailable` on fatal worker failure.
- `GET /readyz` — `503` during graceful shutdown (`stopping`); otherwise checks worker-specific required dependencies:
  - `wp-sync`, `workflow-coordinator`: PostgreSQL (`SELECT 1`). Redis is **not** required for readiness because `WordPressSyncWorker` and `WorkflowCoordinatorWorker` fall back to PostgreSQL dispatch polling.
  - `wp-media-sync`, `media-process`, `media-retention`, `all`: PostgreSQL (`SELECT 1`) **and** MinIO bucket availability (`check_health`).

For `WorkflowCoordinatorWorker` lease, fencing, checkpoint, and incident recovery procedures, see [cp07-workflow-runbooks.md](cp07-workflow-runbooks.md).

Container healthcheck helper:

```bash
uv run icpe worker healthcheck --url http://127.0.0.1:8081/readyz
```

## 3. Graceful Shutdown & Lease Recovery

- On `SIGINT` or `SIGTERM`, `WorkerRunner` marks `/readyz` as `503` (`stopping`), signals every managed worker to stop claiming new jobs, and waits up to `--drain-timeout` seconds (default `30.0s`) for in-flight tasks before cancelling stragglers and disposing the SQLAlchemy engine.
- If a worker crashes mid-job, `120s` leases expire and are reclaimed automatically (`reclaim_expired_leases()` / `reconcile_stale_dispatch()` in `WordPressSyncWorker` and `WordPressMediaSyncWorker`; `MediaRepository.list_due_dispatch` + `claim_processing_job` for `MediaProcessingWorker`).

## 4. Docker Compose Worker Profiles

Start core infrastructure only (unchanged default):

```bash
docker compose -f docker-compose.dev.yml up -d
```

Start independent worker containers alongside infrastructure:

```bash
docker compose -f docker-compose.dev.yml --profile workers up -d
```

Start the single local-dev `worker-all` container:

```bash
docker compose -f docker-compose.dev.yml --profile workers-all up -d
```
