"""Generalized secure GitHub commit status reporter for SEI CI workflows.

Triggered by `workflow_run` (`completed`) on the default branch (`main`). Reads only
trusted GitHub REST API metadata using `GITHUB_TOKEN`, validates repository, workflow
identity & SHA-256 parity, branch, open PR association, and exact PR head SHA lineage,
and publishes independent and aggregate commit statuses without checking out or
trusting PR/validation branch code or workflow artifacts.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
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
WorkflowKind = Literal["backend", "frontend"]

_HEX_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VALIDATION_BRANCH_RE = re.compile(
    r"^(?:infra/sei-validation/pr-(\d+)|infra/sei-pr(\d+)-validation)$"
)
_VALID_RUN_STATUSES = frozenset(
    {"queued", "in_progress", "completed", "requested", "waiting", "pending"}
)

STATUS_CONTEXT_BACKEND = "SEI / Backend"
STATUS_CONTEXT_FRONTEND = "SEI / Frontend"
STATUS_CONTEXT_COMBINED = "SEI / Validation"

# Legacy PR #85 validation workflow digests (used only on infra/sei-pr85-validation).
APPROVED_PR85_BACKEND_WORKFLOW_SHA256 = (
    "67f1e46e5e14e345da8c30c085623dcb83146ff9d65252ba519e2f041dd1df1f"
)
APPROVED_PR85_FRONTEND_WORKFLOW_SHA256 = (
    "5115a5f4c4a451982bc5e338b0ea02c8afbe0470275451707417f0921923ff47"
)


@dataclass(frozen=True)
class WorkflowPairSpec:
    """Paired backend/frontend workflow names, paths, and expected SHA-256 digests."""

    pair_id: Literal["general", "legacy_pr85"]
    backend_name: str
    backend_path: str
    frontend_name: str
    frontend_path: str
    backend_sha256: str | None = None
    frontend_sha256: str | None = None
    required_branch: str | None = None


@dataclass(frozen=True)
class ReporterConfig:
    """Immutable allowlist configuration for generalized SEI status reporting."""

    expected_repo: str = "seoprime90/intelligent-content-studio"
    pr_base_branch: str = "main"
    repo_root: Path = Path(__file__).resolve().parents[2]
    general_backend_sha256: str | None = None
    general_frontend_sha256: str | None = None
    legacy_pr85_backend_sha256: str = APPROVED_PR85_BACKEND_WORKFLOW_SHA256
    legacy_pr85_frontend_sha256: str = APPROVED_PR85_FRONTEND_WORKFLOW_SHA256

    def workflow_pairs(self) -> tuple[WorkflowPairSpec, ...]:
        return (
            WorkflowPairSpec(
                pair_id="general",
                backend_name="SEI Backend CI",
                backend_path=".github/workflows/sei-backend-ci.yml",
                frontend_name="SEI Frontend CI",
                frontend_path=".github/workflows/sei-frontend-ci.yml",
                backend_sha256=self.general_backend_sha256,
                frontend_sha256=self.general_frontend_sha256,
            ),
            WorkflowPairSpec(
                pair_id="legacy_pr85",
                backend_name="SEI PR85 Backend Validation",
                backend_path=".github/workflows/sei-pr85-backend.yml",
                frontend_name="SEI PR85 Frontend Validation",
                frontend_path=".github/workflows/sei-pr85-frontend.yml",
                backend_sha256=self.legacy_pr85_backend_sha256,
                frontend_sha256=self.legacy_pr85_frontend_sha256,
                required_branch="infra/sei-pr85-validation",
            ),
        )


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
    pr_number: int | None = None
    pr_head_sha: str | None = None
    validation_sha: str | None = None
    statuses: tuple[PublishedStatus, ...] = ()
    skipped_duplicates: int = 0


class GitHubApiClient(Protocol):
    """Minimal GitHub REST API interface required by the reporter."""

    def get_pull_request(self, pr_number: int) -> dict[str, Any]: ...

    def list_open_pull_requests(self, *, head: str) -> list[dict[str, Any]]: ...

    def compare_commits(self, base_sha: str, head_sha: str) -> dict[str, Any]: ...

    def get_file_content(self, path: str, *, ref: str) -> tuple[str, str | None]: ...

    def list_workflow_runs(self, *, branch: str, head_sha: str) -> list[dict[str, Any]]: ...

    def get_commit_statuses(self, sha: str) -> dict[str, tuple[str, str, str | None]]: ...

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
                "User-Agent": "icpe-sei-pr-status-reporter",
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
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"GitHub API malformed response ({method} {path}): {type(exc).__name__}"
            ) from None

    def get_pull_request(self, pr_number: int) -> dict[str, Any]:
        data = self._request("GET", f"/repos/{self._repo}/pulls/{pr_number}")
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected PR payload type from GitHub API")
        return data

    def list_open_pull_requests(self, *, head: str) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode({"state": "open", "head": head, "per_page": "10"})
        data = self._request("GET", f"/repos/{self._repo}/pulls?{query}")
        if not isinstance(data, list):
            raise RuntimeError("Unexpected pulls list payload type from GitHub API")
        return [item for item in data if isinstance(item, dict)]

    def compare_commits(self, base_sha: str, head_sha: str) -> dict[str, Any]:
        data = self._request("GET", f"/repos/{self._repo}/compare/{base_sha}...{head_sha}")
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected compare payload type from GitHub API")
        return data

    def get_file_content(self, path: str, *, ref: str) -> tuple[str, str | None]:
        encoded_path = urllib.parse.quote(path, safe="/")
        encoded_ref = urllib.parse.quote(ref, safe="")
        api_path = f"/repos/{self._repo}/contents/{encoded_path}?ref={encoded_ref}"
        data = self._request("GET", api_path)
        if not isinstance(data, dict) or data.get("type") != "file":
            raise RuntimeError(f"Unexpected contents payload for {path!r}")
        if data.get("encoding") != "base64" or not isinstance(data.get("content"), str):
            raise RuntimeError(f"Unsupported contents encoding for {path!r}")
        try:
            compact_b64 = data["content"].replace("\n", "").replace("\r", "")
            decoded = base64.b64decode(compact_b64, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as exc:
            msg = f"Invalid contents payload for {path!r}: {type(exc).__name__}"
            raise RuntimeError(msg) from None
        blob_sha = data.get("sha")
        return decoded, blob_sha if isinstance(blob_sha, str) else None

    def list_workflow_runs(self, *, branch: str, head_sha: str) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode(
            {
                "branch": branch,
                "head_sha": head_sha,
                "event": "push",
                "per_page": "100",
            }
        )
        data = self._request("GET", f"/repos/{self._repo}/actions/runs?{query}")
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected workflow_runs payload type from GitHub API")
        runs = data.get("workflow_runs")
        if not isinstance(runs, list):
            raise RuntimeError("Missing workflow_runs list in GitHub API response")
        validated: list[dict[str, Any]] = []
        for item in runs:
            if not isinstance(item, dict):
                raise RuntimeError("Malformed run entry in workflow_runs GitHub API response")
            validated.append(item)
        return validated

    def get_commit_statuses(self, sha: str) -> dict[str, tuple[str, str, str | None]]:
        data = self._request("GET", f"/repos/{self._repo}/commits/{sha}/status?per_page=100")
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected combined commit status payload type from GitHub API")
        raw_statuses = data.get("statuses")
        if not isinstance(raw_statuses, list):
            return {}
        latest: dict[str, tuple[str, str, str | None]] = {}
        for item in raw_statuses:
            if not isinstance(item, dict):
                continue
            ctx = item.get("context")
            state = item.get("state")
            desc = item.get("description")
            target_url = item.get("target_url")
            if (
                isinstance(ctx, str)
                and ctx not in latest
                and isinstance(state, str)
                and isinstance(desc, str)
            ):
                latest[ctx] = (
                    state,
                    desc,
                    target_url if isinstance(target_url, str) else None,
                )
        return latest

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


def _repo_full_name(container: dict[str, Any], key: str) -> str | None:
    repo_obj = container.get(key)
    if not isinstance(repo_obj, dict):
        return None
    full_name = repo_obj.get("full_name")
    if not isinstance(full_name, str) or not full_name.strip():
        return None
    return full_name


def _match_workflow(
    *,
    name: Any,
    path: Any,
    config: ReporterConfig,
) -> tuple[WorkflowPairSpec, WorkflowKind] | None:
    if not isinstance(path, str) or not path:
        return None
    for pair in config.workflow_pairs():
        if name == pair.backend_name and path == pair.backend_path:
            return pair, "backend"
        if name == pair.frontend_name and path == pair.frontend_path:
            return pair, "frontend"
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


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _validate_run_metadata(
    run: Any,
    *,
    require_completed: bool = False,
) -> tuple[bool, str]:
    if not isinstance(run, dict):
        return False, "Malformed workflow_run object (expected dict)"
    run_id = run.get("id")
    if not _is_positive_int(run_id):
        return False, f"Rejected invalid workflow_run id: {run_id!r}"
    run_number = run.get("run_number")
    if not _is_positive_int(run_number):
        return False, f"Rejected invalid workflow_run run_number: {run_number!r}"
    if "run_attempt" in run and not _is_positive_int(run.get("run_attempt")):
        return False, f"Rejected invalid workflow_run run_attempt: {run.get('run_attempt')!r}"
    status = run.get("status")
    if not isinstance(status, str) or status not in _VALID_RUN_STATUSES:
        return False, f"Rejected invalid workflow_run status: {status!r}"
    if require_completed and status != "completed":
        return False, f"Rejected non-completed trigger workflow_run status: {status!r}"
    conclusion = run.get("conclusion")
    if conclusion is not None and not isinstance(conclusion, str):
        return False, f"Rejected malformed workflow_run conclusion: {conclusion!r}"
    return True, "ok"


def _safe_nonneg_int(value: Any, *, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if value >= 0 else default
    return default


def _run_sort_key(run: dict[str, Any]) -> tuple[int, int, int]:
    return (
        _safe_nonneg_int(run.get("run_number")),
        _safe_nonneg_int(run.get("run_attempt"), default=1),
        _safe_nonneg_int(run.get("id")),
    )


def _select_latest_run(
    runs: list[dict[str, Any]],
    *,
    pair: WorkflowPairSpec,
    kind: WorkflowKind,
    config: ReporterConfig,
    validation_branch: str,
    validation_sha: str,
) -> dict[str, Any] | None:
    matching: list[dict[str, Any]] = []
    for run in runs:
        meta_ok, _ = _validate_run_metadata(run)
        if not meta_ok:
            continue
        if run.get("event") != "push":
            continue
        if run.get("head_branch") != validation_branch:
            continue
        if run.get("head_sha") != validation_sha:
            continue
        if _repo_full_name(run, "repository") != config.expected_repo:
            continue
        if _repo_full_name(run, "head_repository") != config.expected_repo:
            continue
        matched = _match_workflow(name=run.get("name"), path=run.get("path"), config=config)
        if matched is None or matched[0].pair_id != pair.pair_id or matched[1] != kind:
            continue
        matching.append(run)
    if not matching:
        return None
    return max(matching, key=_run_sort_key)


def _merge_trigger_run(
    listed: dict[str, Any] | None,
    trigger_run: dict[str, Any],
) -> dict[str, Any]:
    if trigger_run.get("status") != "completed":
        raise ValueError("Cannot merge non-completed trigger workflow_run")
    if listed is None:
        return trigger_run
    listed_key = _run_sort_key(listed)
    trigger_key = _run_sort_key(trigger_run)
    if trigger_key > listed_key:
        return trigger_run
    if trigger_key == listed_key and listed.get("status") != "completed":
        return trigger_run
    return listed


def _safe_target_url(run: dict[str, Any] | None, expected_repo: str) -> str | None:
    if run is None:
        return None
    url = run.get("html_url")
    prefix = f"https://github.com/{expected_repo}/actions/runs/"
    if isinstance(url, str) and url.startswith(prefix):
        return url
    return None


def _parse_validation_pr_number(branch: str) -> int | None:
    match = _VALIDATION_BRANCH_RE.match(branch)
    if not match:
        return None
    raw_num = match.group(1) or match.group(2)
    return int(raw_num) if raw_num is not None else None


def _validate_pr_object(
    pr: dict[str, Any],
    *,
    config: ReporterConfig,
    expected_pr_number: int | None = None,
    expected_head_branch: str | None = None,
) -> tuple[bool, str, int | None, str | None]:
    pr_num = pr.get("number")
    if isinstance(pr_num, bool) or not isinstance(pr_num, int) or pr_num <= 0:
        return False, f"Invalid PR number in payload: {pr_num!r}", None, None
    if expected_pr_number is not None and pr_num != expected_pr_number:
        return (
            False,
            f"PR number mismatch: expected {expected_pr_number}, got {pr_num!r}",
            None,
            None,
        )
    if pr.get("state") != "open":
        return False, f"PR #{pr_num} is not open (state={pr.get('state')!r})", None, None

    pr_head = pr.get("head")
    pr_base = pr.get("base")
    if not isinstance(pr_head, dict) or not isinstance(pr_base, dict):
        return False, f"PR #{pr_num} is missing head or base metadata", None, None

    head_ref = pr_head.get("ref")
    if not isinstance(head_ref, str) or not head_ref:
        return False, f"PR #{pr_num} has invalid head branch", None, None
    if expected_head_branch is not None and head_ref != expected_head_branch:
        return False, f"PR #{pr_num} head branch mismatch: {head_ref!r}", None, None

    if _repo_full_name(pr_head, "repo") != config.expected_repo:
        return False, f"PR #{pr_num} head repository mismatch", None, None
    if pr_base.get("ref") != config.pr_base_branch:
        return False, f"PR #{pr_num} base branch mismatch: {pr_base.get('ref')!r}", None, None
    if _repo_full_name(pr_base, "repo") != config.expected_repo:
        return False, f"PR #{pr_num} base repository mismatch", None, None

    pr_head_sha = pr_head.get("sha")
    if not _is_valid_sha(pr_head_sha):
        return False, f"PR #{pr_num} has invalid head SHA: {pr_head_sha!r}", None, None
    assert isinstance(pr_head_sha, str)
    return True, "ok", pr_num, pr_head_sha


def _compare_covers_pr_head(
    compare: dict[str, Any],
    *,
    pr_head_sha: str,
    validation_sha: str,
    pair: WorkflowPairSpec,
) -> tuple[bool, str]:
    status = compare.get("status")
    behind_by = compare.get("behind_by")
    if isinstance(behind_by, bool) or not isinstance(behind_by, int) or behind_by != 0:
        return (
            False,
            f"Validation commit is stale or diverged from PR head (status={status!r}, "
            f"behind_by={behind_by!r})",
        )

    files = compare.get("files")
    if not isinstance(files, list):
        return False, "Compare API response is missing valid 'files' list"

    allowed_paths = {pair.backend_path, pair.frontend_path}
    if status == "identical":
        if pr_head_sha != validation_sha or files:
            return False, "Compare API 'identical' status inconsistent with SHA or files"
        return True, "ok"

    if status != "ahead" or not files:
        return (
            False,
            f"Validation commit compare check failed (status={status!r}, files={len(files)})",
        )

    seen_paths: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            return False, "Compare API 'files' contains a malformed non-dict entry"
        filename = entry.get("filename")
        file_status = entry.get("status")
        if not isinstance(filename, str) or not filename.strip():
            return False, "Compare API 'files' entry is missing a valid 'filename'"
        if file_status not in ("added", "modified"):
            return (
                False,
                f"Compare API 'files' entry {filename!r} has invalid status {file_status!r}",
            )
        if filename in seen_paths:
            return False, f"Compare API 'files' contains duplicate entry {filename!r}"
        seen_paths.add(filename)

    if pair.pair_id == "legacy_pr85" and seen_paths != allowed_paths:
        return (
            False,
            "Legacy PR #85 validation diff must contain exactly the two SEI workflow files "
            f"(got {sorted(seen_paths)!r})",
        )
    if not seen_paths.issubset(allowed_paths):
        unexpected = sorted(seen_paths - allowed_paths)
        return (
            False,
            f"Validation commit differs from PR head outside SEI workflows: {unexpected!r}",
        )
    return True, "ok"


def _expected_workflow_sha256(
    *,
    pair: WorkflowPairSpec,
    kind: WorkflowKind,
    config: ReporterConfig,
) -> str | None:
    configured = pair.backend_sha256 if kind == "backend" else pair.frontend_sha256
    if configured is not None:
        return configured if _SHA256_RE.match(configured) else None
    rel_path = pair.backend_path if kind == "backend" else pair.frontend_path
    trusted_file = config.repo_root / rel_path
    if not trusted_file.is_file():
        return None
    return hashlib.sha256(trusted_file.read_bytes()).hexdigest()


def _verify_validation_workflows(
    client: GitHubApiClient,
    *,
    pair: WorkflowPairSpec,
    compare: dict[str, Any] | None,
    validation_sha: str,
    config: ReporterConfig,
) -> tuple[bool, str]:
    compare_blob_shas: dict[str, str] = {}
    if compare is not None:
        for entry in compare.get("files") or []:
            if isinstance(entry, dict):
                fn = entry.get("filename")
                blob_sha = entry.get("sha")
                if isinstance(fn, str) and isinstance(blob_sha, str) and blob_sha:
                    compare_blob_shas[fn] = blob_sha

    targets: tuple[tuple[WorkflowKind, str], ...] = (
        ("backend", pair.backend_path),
        ("frontend", pair.frontend_path),
    )
    for kind, path in targets:
        expected_sha256 = _expected_workflow_sha256(pair=pair, kind=kind, config=config)
        if expected_sha256 is None:
            return False, f"Trusted baseline SHA-256 unavailable for {path!r}"

        content, fetched_blob_sha = client.get_file_content(path, ref=validation_sha)
        expected_blob_sha = compare_blob_shas.get(path)
        if expected_blob_sha is not None and fetched_blob_sha != expected_blob_sha:
            return False, f"Blob SHA mismatch for workflow {path!r}"

        if not isinstance(content, str) or not content:
            return False, f"Validation {kind} workflow content is empty"

        actual_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(actual_sha256, expected_sha256):
            return False, f"Validation {kind} workflow SHA-256 mismatch (got {actual_sha256[:12]})"
    return True, "ok"


def _resolve_pr_and_lineage(
    client: GitHubApiClient,
    *,
    pair: WorkflowPairSpec,
    head_branch: str,
    validation_sha: str,
    config: ReporterConfig,
) -> tuple[bool, str, int | None, str | None, dict[str, Any] | None]:
    pr_num_from_branch = _parse_validation_pr_number(head_branch)
    if pr_num_from_branch is not None:
        pr = client.get_pull_request(pr_num_from_branch)
        ok, reason, pr_num, pr_head_sha = _validate_pr_object(
            pr,
            config=config,
            expected_pr_number=pr_num_from_branch,
        )
        if not ok or pr_num is None or pr_head_sha is None:
            return False, reason, None, None, None

        compare = client.compare_commits(pr_head_sha, validation_sha)
        covers_ok, compare_reason = _compare_covers_pr_head(
            compare,
            pr_head_sha=pr_head_sha,
            validation_sha=validation_sha,
            pair=pair,
        )
        if not covers_ok:
            return False, compare_reason, pr_num, pr_head_sha, None
        return True, "ok", pr_num, pr_head_sha, compare

    owner = config.expected_repo.split("/", 1)[0]
    open_prs = client.list_open_pull_requests(head=f"{owner}:{head_branch}")
    valid_prs: list[tuple[int, str]] = []
    for candidate in open_prs:
        ok, _reason, pr_num, pr_head_sha = _validate_pr_object(
            candidate,
            config=config,
            expected_head_branch=head_branch,
        )
        if ok and pr_num is not None and pr_head_sha is not None:
            valid_prs.append((pr_num, pr_head_sha))

    if not valid_prs:
        msg = f"No open PR targeting {config.pr_base_branch!r} for {head_branch!r}"
        return False, msg, None, None, None
    if len(valid_prs) > 1:
        return False, f"Ambiguous open PRs ({len(valid_prs)}) for {head_branch!r}", None, None, None

    pr_num, pr_head_sha = valid_prs[0]
    if validation_sha != pr_head_sha:
        return (
            False,
            f"Stale validation SHA {validation_sha[:7]} != PR #{pr_num} head {pr_head_sha[:7]}",
            pr_num,
            pr_head_sha,
            None,
        )
    return True, "ok", pr_num, pr_head_sha, None


def evaluate_and_report(
    event_payload: dict[str, Any],
    client: GitHubApiClient,
    config: ReporterConfig | None = None,
) -> ReportOutcome:
    """Validate event provenance and publish SEI commit statuses onto the PR's head SHA."""
    cfg = config or ReporterConfig()

    repo_full = _repo_full_name(event_payload, "repository")
    if repo_full != cfg.expected_repo:
        return ReportOutcome(
            published=False,
            reason=f"Rejected unexpected or missing repository: {repo_full!r}",
        )

    action = event_payload.get("action")
    if action is not None and action != "completed":
        return ReportOutcome(
            published=False,
            reason=f"Rejected non-completed workflow_run action: {action!r}",
        )

    trigger_run = event_payload.get("workflow_run")
    if not isinstance(trigger_run, dict):
        return ReportOutcome(published=False, reason="Missing workflow_run payload")
    trigger_ok, trigger_reason = _validate_run_metadata(trigger_run, require_completed=True)
    if not trigger_ok:
        return ReportOutcome(published=False, reason=trigger_reason)

    raw_workflow = event_payload.get("workflow")
    if raw_workflow is not None and not isinstance(raw_workflow, dict):
        return ReportOutcome(published=False, reason="Malformed workflow payload")
    run_path = trigger_run.get("path")
    wf_path = raw_workflow.get("path") if isinstance(raw_workflow, dict) else None
    if run_path is not None and wf_path is not None and run_path != wf_path:
        return ReportOutcome(
            published=False,
            reason=f"Workflow path mismatch between workflow_run and workflow: {run_path!r}",
        )
    trigger_path = run_path if run_path is not None else wf_path
    matched = _match_workflow(name=trigger_run.get("name"), path=trigger_path, config=cfg)
    if matched is None:
        return ReportOutcome(
            published=False,
            reason=(
                "Rejected missing or unexpected workflow/path: "
                f"name={trigger_run.get('name')!r}, path={trigger_path!r}"
            ),
        )
    pair, trigger_kind = matched

    trigger_repo = _repo_full_name(trigger_run, "repository")
    if trigger_repo != cfg.expected_repo:
        return ReportOutcome(
            published=False,
            reason=f"Rejected missing or mismatched workflow_run repository: {trigger_repo!r}",
        )

    head_repo = _repo_full_name(trigger_run, "head_repository")
    if head_repo != cfg.expected_repo:
        return ReportOutcome(
            published=False,
            reason=f"Rejected missing or unexpected head_repository: {head_repo!r}",
        )

    if trigger_run.get("event") != "push":
        return ReportOutcome(
            published=False,
            reason=f"Rejected non-push trigger event: {trigger_run.get('event')!r}",
        )

    head_branch = trigger_run.get("head_branch")
    if not isinstance(head_branch, str) or not head_branch.strip() or head_branch == "main":
        return ReportOutcome(
            published=False,
            reason=f"Rejected invalid or default validation branch: {head_branch!r}",
        )
    if pair.required_branch is not None and head_branch != pair.required_branch:
        return ReportOutcome(
            published=False,
            reason=f"Rejected wrong branch {head_branch!r} for {pair.pair_id}",
        )

    validation_sha = trigger_run.get("head_sha")
    if not _is_valid_sha(validation_sha):
        return ReportOutcome(
            published=False,
            reason=f"Rejected invalid validation head_sha: {validation_sha!r}",
        )
    assert isinstance(validation_sha, str)

    pr_ok, pr_reason, pr_num, pr_head_sha, compare = _resolve_pr_and_lineage(
        client,
        pair=pair,
        head_branch=head_branch,
        validation_sha=validation_sha,
        config=cfg,
    )
    if not pr_ok or pr_num is None or pr_head_sha is None:
        return ReportOutcome(
            published=False,
            reason=pr_reason,
            pr_number=pr_num,
            pr_head_sha=pr_head_sha,
            validation_sha=validation_sha,
        )

    workflows_ok, workflow_reason = _verify_validation_workflows(
        client,
        pair=pair,
        compare=compare,
        validation_sha=validation_sha,
        config=cfg,
    )
    if not workflows_ok:
        return ReportOutcome(
            published=False,
            reason=workflow_reason,
            pr_number=pr_num,
            pr_head_sha=pr_head_sha,
            validation_sha=validation_sha,
        )

    runs = client.list_workflow_runs(branch=head_branch, head_sha=validation_sha)
    for listed_run in runs:
        listed_ok, listed_reason = _validate_run_metadata(listed_run)
        if not listed_ok:
            return ReportOutcome(
                published=False,
                reason=listed_reason,
                pr_number=pr_num,
                pr_head_sha=pr_head_sha,
                validation_sha=validation_sha,
            )
    backend_run = _select_latest_run(
        runs,
        pair=pair,
        kind="backend",
        config=cfg,
        validation_branch=head_branch,
        validation_sha=validation_sha,
    )
    frontend_run = _select_latest_run(
        runs,
        pair=pair,
        kind="frontend",
        config=cfg,
        validation_branch=head_branch,
        validation_sha=validation_sha,
    )
    if trigger_kind == "backend":
        backend_run = _merge_trigger_run(backend_run, trigger_run)
    else:
        frontend_run = _merge_trigger_run(frontend_run, trigger_run)

    completed_or_known = [r for r in (backend_run, frontend_run) if r is not None]
    combined_target_run = (
        max(completed_or_known, key=_run_sort_key) if completed_or_known else trigger_run
    )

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
                f"Backend validation {backend_state} on {short_val} (run {backend_run.get('id')})"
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
                f"SEI PR #{pr_num} validation {combined_state} on {short_val} "
                f"(backend={backend_state}, frontend={frontend_state})"
            ),
            target_url=_safe_target_url(combined_target_run, cfg.expected_repo),
        ),
    ]

    existing = client.get_commit_statuses(pr_head_sha)
    skipped_duplicates = 0
    for item in statuses:
        current = existing.get(item.context)
        desired = (item.state, item.description[:140], item.target_url)
        if current == desired:
            skipped_duplicates += 1
            continue
        client.create_commit_status(item)

    return ReportOutcome(
        published=True,
        reason="Published SEI validation commit statuses",
        pr_number=pr_num,
        pr_head_sha=pr_head_sha,
        validation_sha=validation_sha,
        statuses=tuple(statuses),
        skipped_duplicates=skipped_duplicates,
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
        f"Evaluated {len(outcome.statuses)} commit statuses for PR #{outcome.pr_number} "
        f"head {outcome.pr_head_sha} from validation commit {outcome.validation_sha} "
        f"(skipped_duplicates={outcome.skipped_duplicates}):"
    )
    for item in outcome.statuses:
        print(f"  - {item.context}: {item.state} ({item.description})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
