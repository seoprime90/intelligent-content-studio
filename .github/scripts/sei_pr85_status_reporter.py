"""Secure GitHub commit status reporter for PR #85 SEI validation workflows.

Triggered by `workflow_run` (`completed`) on the default branch (`main`). Reads only
trusted GitHub REST API metadata using `GITHUB_TOKEN`, validates repository, workflow,
branch, PR state, and commit lineage, and publishes commit statuses onto PR #85's
current head SHA without checking out or trusting PR/validation branch code.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

CommitState = Literal["success", "failure", "pending"]

_HEX_SHA_RE = re.compile(r"^[0-9a-f]{40}$")

STATUS_CONTEXT_BACKEND = "SEI / PR85 Backend"
STATUS_CONTEXT_FRONTEND = "SEI / PR85 Frontend"
STATUS_CONTEXT_COMBINED = "SEI / PR85 Validation"


@dataclass(frozen=True)
class ReporterConfig:
    """Immutable allowlist configuration for PR #85 SEI status reporting."""

    expected_repo: str = "seoprime90/intelligent-content-studio"
    validation_branch: str = "infra/sei-pr85-validation"
    pr_number: int = 85
    pr_head_branch: str = "fix/gsc-seo-rankmath-integrations"
    pr_base_branch: str = "main"
    backend_workflow_name: str = "SEI PR85 Backend Validation"
    backend_workflow_path: str = ".github/workflows/sei-pr85-backend.yml"
    frontend_workflow_name: str = "SEI PR85 Frontend Validation"
    frontend_workflow_path: str = ".github/workflows/sei-pr85-frontend.yml"


@dataclass(frozen=True)
class PublishedStatus:
    """Record of one commit status payload prepared or sent to GitHub."""

    sha: str
    context: str
    state: CommitState
    description: str
    target_url: str | None = None


@dataclass(frozen=True)
class ReportOutcome:
    """Result of evaluating a `workflow_run` event."""

    published: bool
    reason: str
    pr_head_sha: str | None = None
    validation_sha: str | None = None
    statuses: tuple[PublishedStatus, ...] = ()


class GitHubApiClient(Protocol):
    """Minimal GitHub REST API interface required by the reporter."""

    def get_pull_request(self, pr_number: int) -> dict[str, Any]: ...

    def compare_commits(self, base_sha: str, head_sha: str) -> dict[str, Any]: ...

    def list_workflow_runs(self, *, branch: str, head_sha: str) -> list[dict[str, Any]]: ...

    def create_commit_status(self, status: PublishedStatus) -> None: ...


class UrllibGitHubClient:
    """Stdlib-only GitHub REST API client that never logs or exposes tokens."""

    def __init__(
        self,
        *,
        repo: str,
        token: str,
        api_base: str = "https://api.github.com",
        timeout_seconds: float = 20.0,
    ) -> None:
        if not token.strip():
            raise ValueError("GITHUB_TOKEN must be non-empty")
        self._repo = repo
        self._token = token.strip()
        self._api_base = api_base.rstrip("/")
        self._timeout = timeout_seconds

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{self._api_base}{path}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=body,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "icpe-sei-pr85-status-reporter",
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"GitHub API request failed ({method} {path}): HTTP {exc.code}"
            ) from None
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"GitHub API network error ({method} {path}): {type(exc.reason).__name__}"
            ) from None

    def get_pull_request(self, pr_number: int) -> dict[str, Any]:
        data = self._request("GET", f"/repos/{self._repo}/pulls/{pr_number}")
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected PR payload type from GitHub API")
        return data

    def compare_commits(self, base_sha: str, head_sha: str) -> dict[str, Any]:
        data = self._request("GET", f"/repos/{self._repo}/compare/{base_sha}...{head_sha}")
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected compare payload type from GitHub API")
        return data

    def list_workflow_runs(self, *, branch: str, head_sha: str) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode(
            {
                "branch": branch,
                "head_sha": head_sha,
                "event": "push",
                "per_page": "50",
            }
        )
        data = self._request("GET", f"/repos/{self._repo}/actions/runs?{query}")
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected workflow_runs payload type from GitHub API")
        runs = data.get("workflow_runs")
        if not isinstance(runs, list):
            raise RuntimeError("Missing workflow_runs list in GitHub API response")
        return [r for r in runs if isinstance(r, dict)]

    def create_commit_status(self, status: PublishedStatus) -> None:
        payload: dict[str, Any] = {
            "state": status.state,
            "context": status.context,
            "description": status.description[:140],
        }
        if status.target_url:
            payload["target_url"] = status.target_url
        self._request("POST", f"/repos/{self._repo}/statuses/{status.sha}", payload=payload)


def _is_valid_sha(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX_SHA_RE.match(value))


def _workflow_kind(
    *,
    name: Any,
    path: Any,
    config: ReporterConfig,
) -> Literal["backend", "frontend"] | None:
    if name == config.backend_workflow_name:
        if path is not None and path != config.backend_workflow_path:
            return None
        return "backend"
    if name == config.frontend_workflow_name:
        if path is not None and path != config.frontend_workflow_path:
            return None
        return "frontend"
    return None


def map_run_state(run: dict[str, Any] | None) -> CommitState:
    """Map a GitHub workflow_run object to a fail-closed commit status state."""
    if run is None:
        return "pending"
    if run.get("status") != "completed":
        return "pending"
    if run.get("conclusion") == "success":
        return "success"
    return "failure"


def _select_latest_run(
    runs: list[dict[str, Any]],
    *,
    kind: Literal["backend", "frontend"],
    config: ReporterConfig,
    validation_sha: str,
) -> dict[str, Any] | None:
    matching: list[dict[str, Any]] = []
    for run in runs:
        if run.get("event") != "push":
            continue
        if run.get("head_branch") != config.validation_branch:
            continue
        if run.get("head_sha") != validation_sha:
            continue
        run_repo = run.get("repository", {}).get("full_name")
        if run_repo is not None and run_repo != config.expected_repo:
            continue
        head_repo = run.get("head_repository", {}).get("full_name")
        if head_repo is not None and head_repo != config.expected_repo:
            continue
        if _workflow_kind(name=run.get("name"), path=run.get("path"), config=config) != kind:
            continue
        matching.append(run)
    if not matching:
        return None
    return max(
        matching,
        key=lambda r: (int(r.get("run_number") or 0), int(r.get("id") or 0)),
    )


def _merge_trigger_run(
    listed: dict[str, Any] | None,
    trigger_run: dict[str, Any],
) -> dict[str, Any]:
    if listed is None:
        return trigger_run
    listed_key = (int(listed.get("run_number") or 0), int(listed.get("id") or 0))
    trigger_key = (int(trigger_run.get("run_number") or 0), int(trigger_run.get("id") or 0))
    return trigger_run if trigger_key >= listed_key else listed


def _safe_target_url(run: dict[str, Any] | None, expected_repo: str) -> str | None:
    if run is None:
        return None
    url = run.get("html_url")
    prefix = f"https://github.com/{expected_repo}/actions/runs/"
    if isinstance(url, str) and url.startswith(prefix):
        return url
    return None


def _compare_covers_pr_head(
    compare: dict[str, Any],
    config: ReporterConfig,
) -> tuple[bool, str]:
    status = compare.get("status")
    behind_by = compare.get("behind_by")
    if status not in ("identical", "ahead") or behind_by != 0:
        return (
            False,
            f"Validation commit is stale or diverged from PR head (status={status!r}, "
            f"behind_by={behind_by!r})",
        )

    files = compare.get("files")
    if isinstance(files, list):
        allowed_diff_paths = {config.backend_workflow_path, config.frontend_workflow_path}
        unexpected = [
            f.get("filename")
            for f in files
            if isinstance(f, dict) and f.get("filename") not in allowed_diff_paths
        ]
        if unexpected:
            return (
                False,
                f"Validation commit differs from PR head outside SEI workflows: {unexpected!r}",
            )
    return True, "ok"


def evaluate_and_report(
    event_payload: dict[str, Any],
    client: GitHubApiClient,
    config: ReporterConfig | None = None,
) -> ReportOutcome:
    """Validate event provenance and publish SEI commit statuses onto PR #85's head SHA."""
    cfg = config or ReporterConfig()

    repo_full = (event_payload.get("repository") or {}).get("full_name")
    if repo_full != cfg.expected_repo:
        return ReportOutcome(
            published=False,
            reason=f"Rejected unexpected repository: {repo_full!r}",
        )

    trigger_run = event_payload.get("workflow_run")
    if not isinstance(trigger_run, dict):
        return ReportOutcome(published=False, reason="Missing workflow_run payload")

    workflow_obj = event_payload.get("workflow") or {}
    trigger_path = trigger_run.get("path") or (
        workflow_obj.get("path") if isinstance(workflow_obj, dict) else None
    )
    trigger_kind = _workflow_kind(
        name=trigger_run.get("name"),
        path=trigger_path,
        config=cfg,
    )
    if trigger_kind is None:
        return ReportOutcome(
            published=False,
            reason=f"Rejected unexpected workflow: {trigger_run.get('name')!r}",
        )

    trigger_repo = (trigger_run.get("repository") or {}).get("full_name")
    if trigger_repo is not None and trigger_repo != cfg.expected_repo:
        return ReportOutcome(
            published=False,
            reason=f"Rejected workflow_run repository mismatch: {trigger_repo!r}",
        )

    head_repo = (trigger_run.get("head_repository") or {}).get("full_name")
    if head_repo is not None and head_repo != cfg.expected_repo:
        return ReportOutcome(
            published=False,
            reason=f"Rejected fork/unexpected head repository: {head_repo!r}",
        )

    if trigger_run.get("event") != "push":
        return ReportOutcome(
            published=False,
            reason=f"Rejected non-push trigger event: {trigger_run.get('event')!r}",
        )

    if trigger_run.get("head_branch") != cfg.validation_branch:
        return ReportOutcome(
            published=False,
            reason=f"Rejected wrong validation branch: {trigger_run.get('head_branch')!r}",
        )

    validation_sha = trigger_run.get("head_sha")
    if not _is_valid_sha(validation_sha):
        return ReportOutcome(
            published=False,
            reason=f"Rejected invalid validation head_sha: {validation_sha!r}",
        )
    assert isinstance(validation_sha, str)

    pr = client.get_pull_request(cfg.pr_number)
    if pr.get("number") != cfg.pr_number:
        return ReportOutcome(
            published=False,
            reason=f"PR number mismatch: expected {cfg.pr_number}, got {pr.get('number')!r}",
        )
    if pr.get("state") != "open":
        return ReportOutcome(
            published=False,
            reason=f"PR #{cfg.pr_number} is not open (state={pr.get('state')!r})",
        )

    pr_head = pr.get("head") or {}
    pr_base = pr.get("base") or {}
    if pr_head.get("ref") != cfg.pr_head_branch:
        return ReportOutcome(
            published=False,
            reason=f"PR #{cfg.pr_number} head branch mismatch: {pr_head.get('ref')!r}",
        )
    pr_head_repo = (pr_head.get("repo") or {}).get("full_name")
    if pr_head_repo != cfg.expected_repo:
        return ReportOutcome(
            published=False,
            reason=f"PR #{cfg.pr_number} head repository mismatch: {pr_head_repo!r}",
        )
    if pr_base.get("ref") != cfg.pr_base_branch:
        return ReportOutcome(
            published=False,
            reason=f"PR #{cfg.pr_number} base branch mismatch: {pr_base.get('ref')!r}",
        )

    pr_head_sha = pr_head.get("sha")
    if not _is_valid_sha(pr_head_sha):
        return ReportOutcome(
            published=False,
            reason=f"PR #{cfg.pr_number} has invalid head SHA: {pr_head_sha!r}",
        )
    assert isinstance(pr_head_sha, str)

    compare = client.compare_commits(pr_head_sha, validation_sha)
    covers_ok, compare_reason = _compare_covers_pr_head(compare, cfg)
    if not covers_ok:
        return ReportOutcome(
            published=False,
            reason=compare_reason,
            pr_head_sha=pr_head_sha,
            validation_sha=validation_sha,
        )

    runs = client.list_workflow_runs(branch=cfg.validation_branch, head_sha=validation_sha)
    backend_run = _select_latest_run(
        runs, kind="backend", config=cfg, validation_sha=validation_sha
    )
    frontend_run = _select_latest_run(
        runs, kind="frontend", config=cfg, validation_sha=validation_sha
    )
    if trigger_kind == "backend":
        backend_run = _merge_trigger_run(backend_run, trigger_run)
    else:
        frontend_run = _merge_trigger_run(frontend_run, trigger_run)

    backend_state = map_run_state(backend_run)
    frontend_state = map_run_state(frontend_run)

    if backend_state == "success" and frontend_state == "success":
        combined_state: CommitState = "success"
    elif backend_state == "failure" or frontend_state == "failure":
        combined_state = "failure"
    else:
        combined_state = "pending"

    short_val = validation_sha[:7]
    statuses: list[PublishedStatus] = [
        PublishedStatus(
            sha=pr_head_sha,
            context=STATUS_CONTEXT_BACKEND,
            state=backend_state,
            description=(
                f"Backend validation {backend_state} on {short_val} "
                f"(run {backend_run.get('id')})"
                if backend_run is not None
                else f"Waiting for SEI backend validation on {short_val}"
            ),
            target_url=_safe_target_url(backend_run, cfg.expected_repo),
        ),
        PublishedStatus(
            sha=pr_head_sha,
            context=STATUS_CONTEXT_FRONTEND,
            state=frontend_state,
            description=(
                f"Frontend validation {frontend_state} on {short_val} "
                f"(run {frontend_run.get('id')})"
                if frontend_run is not None
                else f"Waiting for SEI frontend validation on {short_val}"
            ),
            target_url=_safe_target_url(frontend_run, cfg.expected_repo),
        ),
        PublishedStatus(
            sha=pr_head_sha,
            context=STATUS_CONTEXT_COMBINED,
            state=combined_state,
            description=(
                f"SEI PR #85 validation {combined_state} on {short_val} "
                f"(backend={backend_state}, frontend={frontend_state})"
            ),
            target_url=_safe_target_url(trigger_run, cfg.expected_repo),
        ),
    ]

    for item in statuses:
        client.create_commit_status(item)

    return ReportOutcome(
        published=True,
        reason="Published SEI validation commit statuses",
        pr_head_sha=pr_head_sha,
        validation_sha=validation_sha,
        statuses=tuple(statuses),
    )


def main() -> int:
    """CLI entrypoint executed inside GitHub Actions `workflow_run`."""
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "seoprime90/intelligent-content-studio").strip()

    if not event_path:
        print("GITHUB_EVENT_PATH is not set", file=sys.stderr)
        return 1
    if not token:
        print("GITHUB_TOKEN is not set", file=sys.stderr)
        return 1

    payload = json.loads(Path(event_path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        print("Invalid GitHub event payload", file=sys.stderr)
        return 1

    cfg = ReporterConfig(expected_repo=repo)
    client = UrllibGitHubClient(repo=cfg.expected_repo, token=token)
    outcome = evaluate_and_report(payload, client, cfg)

    if not outcome.published:
        print(f"Skipped status reporting: {outcome.reason}")
        return 0

    print(
        f"Published {len(outcome.statuses)} commit statuses to PR #{cfg.pr_number} "
        f"head {outcome.pr_head_sha} from validation commit {outcome.validation_sha}:"
    )
    for item in outcome.statuses:
        print(f"  - {item.context}: {item.state} ({item.description})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
