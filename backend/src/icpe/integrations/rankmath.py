"""Rank Math SEO metadata write adapter with SSRF protection and read-back verification."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from icpe.config import get_settings
from icpe.security.network import SSRFError, build_ssrf_safe_async_client

APPROVED_RANKMATH_KEYS: tuple[str, ...] = (
    "rank_math_title",
    "rank_math_description",
    "rank_math_focus_keyword",
    "rank_math_canonical_url",
    "rank_math_robots",
)


@dataclass(frozen=True, slots=True)
class RankMathSyncResult:
    """Outcome of a Rank Math metadata write + authenticated `context=edit` read-back."""

    ok: bool
    verified: bool
    strategy_used: Literal["rest_meta", "rankmath_api", "none"]
    submitted_keys: list[str] = field(default_factory=list)
    mismatched_fields: dict[str, str] = field(default_factory=dict)
    error_code: str | None = None
    message: str = ""


def build_approved_rankmath_meta(
    *,
    seo_title: str,
    meta_description: str,
    focus_keyword: str,
    secondary_keywords: list[str],
    canonical_url: str | None,
    robots_json: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Build the V1 5-field Rank Math `meta` payload (excludes schema_json_ld)."""
    meta: dict[str, Any] = {}

    title_clean = seo_title.strip()
    if title_clean:
        meta["rank_math_title"] = title_clean

    desc_clean = meta_description.strip()
    if desc_clean:
        meta["rank_math_description"] = desc_clean

    keywords: list[str] = []
    seen_kw: set[str] = set()
    for raw_kw in [focus_keyword, *secondary_keywords]:
        cleaned = str(raw_kw).strip()
        if cleaned and cleaned.lower() not in seen_kw:
            seen_kw.add(cleaned.lower())
            keywords.append(cleaned)
    if keywords:
        meta["rank_math_focus_keyword"] = ", ".join(keywords)

    if canonical_url and canonical_url.strip():
        meta["rank_math_canonical_url"] = canonical_url.strip()

    if isinstance(robots_json, Mapping):
        index_val = "index" if bool(robots_json.get("index", True)) else "noindex"
        follow_val = "follow" if bool(robots_json.get("follow", True)) else "nofollow"
        meta["rank_math_robots"] = [index_val, follow_val]

    return meta


def _normalize_keywords(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip().lower() for item in raw if str(item).strip()]
    return [part.strip().lower() for part in str(raw or "").split(",") if part.strip()]


def _normalize_robots(raw: Any) -> set[str]:
    if isinstance(raw, list):
        return {str(item).strip().lower() for item in raw if str(item).strip()}
    if isinstance(raw, str):
        return {part.strip().lower() for part in raw.split(",") if part.strip()}
    return set()


def verify_rankmath_readback(
    *,
    submitted_meta: Mapping[str, Any],
    observed_meta: Mapping[str, Any],
) -> dict[str, str]:
    """Compare submitted Rank Math fields against authenticated `context=edit` read-back."""
    mismatches: dict[str, str] = {}
    for key, expected in submitted_meta.items():
        if key not in APPROVED_RANKMATH_KEYS:
            continue
        if key not in observed_meta or observed_meta[key] is None:
            mismatches[key] = "missing_on_readback"
            continue
        actual = observed_meta[key]
        if key in ("rank_math_title", "rank_math_description", "rank_math_canonical_url"):
            if str(actual).strip() != str(expected).strip():
                mismatches[key] = f"expected {expected!r}, got {actual!r}"
        elif key == "rank_math_focus_keyword":
            if _normalize_keywords(actual) != _normalize_keywords(expected):
                mismatches[key] = f"expected {expected!r}, got {actual!r}"
        elif key == "rank_math_robots" and _normalize_robots(actual) != _normalize_robots(expected):
            mismatches[key] = f"expected {expected!r}, got {actual!r}"
    return mismatches


def _is_rest_meta_incompatibility(resp: httpx.Response) -> bool:
    """Identify explicit WP REST meta registration incompatibility (never generic 400/403)."""
    if resp.status_code != 400:
        return False
    try:
        payload = resp.json()
    except ValueError:
        return False
    if not isinstance(payload, dict):
        return False
    code = str(payload.get("code") or "").lower()
    if code == "rest_invalid_param":
        data = payload.get("data")
        if isinstance(data, dict):
            params = data.get("params")
            if isinstance(params, dict) and "meta" in params:
                return True
    return False


class RankMathAdapter:
    """SSRF-guarded adapter for Rank Math SEO metadata writes and read-back verification."""

    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        app_password: str,
        verify_ssl: bool = True,
        timeout_seconds: float = 20.0,
        client: httpx.AsyncClient | None = None,
        icpe_env: str | None = None,
        egress_proxy_url: str | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = base_url.strip().rstrip("/")
        self.username = username
        self.app_password = app_password
        self.verify_ssl = verify_ssl
        self.timeout_seconds = timeout_seconds
        self._external_client = client
        self.icpe_env = icpe_env or settings.icpe_env
        self.egress_proxy_url = (
            egress_proxy_url if egress_proxy_url is not None else settings.wp_egress_proxy_url
        )

    def _auth(self) -> tuple[str, str] | None:
        if self.username and self.app_password:
            return (self.username, self.app_password)
        return None

    async def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._external_client is not None:
            return self._external_client, False
        client = build_ssrf_safe_async_client(
            base_url=self.base_url,
            icpe_env=self.icpe_env,
            auth=self._auth(),
            verify_ssl=self.verify_ssl,
            timeout_seconds=self.timeout_seconds,
            headers={"Accept": "application/json", "User-Agent": "ICPE-RankMath/0.1"},
            egress_proxy_url=self.egress_proxy_url,
            pre_resolve_dns=False,
        )
        return client, True

    async def sync_post_meta(
        self,
        *,
        wp_post_id: str,
        meta: Mapping[str, Any],
        advertised_mode: Literal["rest_meta", "rankmath_api", "none"],
        rankmath_detected: bool = False,
        rankmath_api_available: bool = False,
    ) -> RankMathSyncResult:
        """Write approved Rank Math `meta` to an existing WP post and verify via `context=edit`."""
        filtered_meta = {
            k: v for k, v in meta.items() if k in APPROVED_RANKMATH_KEYS and v is not None
        }
        submitted_keys = list(filtered_meta.keys())
        if not submitted_keys:
            return RankMathSyncResult(
                ok=False,
                verified=False,
                strategy_used="none",
                error_code="rankmath_empty_payload",
                message="No approved Rank Math metadata fields were provided to sync.",
            )

        if advertised_mode == "none":
            return RankMathSyncResult(
                ok=False,
                verified=False,
                strategy_used="none",
                submitted_keys=submitted_keys,
                error_code="rankmath_meta_unwritable",
                message=(
                    "Rank Math REST metadata is not exposed on this WordPress site; "
                    "add the read/write register_post_meta snippet to enable SEO sync."
                ),
            )

        try:
            client, owns = await self._get_client()
        except SSRFError as exc:
            return RankMathSyncResult(
                ok=False,
                verified=False,
                strategy_used=advertised_mode,
                submitted_keys=submitted_keys,
                error_code="ssrf_blocked",
                message=f"Rank Math sync blocked by SSRF policy: {exc}",
            )

        strategy_used: Literal["rest_meta", "rankmath_api"] = advertised_mode
        try:
            if advertised_mode == "rest_meta":
                # Primary write: POST /wp-json/wp/v2/posts/{id} with `meta` ONLY.
                write_resp = await client.post(
                    f"{self.base_url}/wp-json/wp/v2/posts/{wp_post_id}",
                    json={"meta": filtered_meta},
                )
                if _is_rest_meta_incompatibility(write_resp):
                    if not rankmath_api_available:
                        return RankMathSyncResult(
                            ok=False,
                            verified=False,
                            strategy_used=strategy_used,
                            submitted_keys=submitted_keys,
                            error_code="rankmath_meta_unwritable",
                            message=(
                                "WordPress rejected REST `meta` parameter and Rank Math API "
                                "capability is not explicitly advertised/verified; failing closed."
                            ),
                        )
                    strategy_used = "rankmath_api"
                    write_resp = await self._post_update_meta(
                        client, wp_post_id=wp_post_id, meta=filtered_meta
                    )
            else:
                strategy_used = "rankmath_api"
                write_resp = await self._post_update_meta(
                    client, wp_post_id=wp_post_id, meta=filtered_meta
                )

            if write_resp.status_code in (401, 403):
                return RankMathSyncResult(
                    ok=False,
                    verified=False,
                    strategy_used=strategy_used,
                    submitted_keys=submitted_keys,
                    error_code="rankmath_auth_failed",
                    message=(
                        f"Rank Math write rejected with HTTP {write_resp.status_code}; "
                        "check WordPress Application Password permissions."
                    ),
                )
            if write_resp.status_code >= 400:
                return RankMathSyncResult(
                    ok=False,
                    verified=False,
                    strategy_used=strategy_used,
                    submitted_keys=submitted_keys,
                    error_code=f"rankmath_http_{write_resp.status_code}",
                    message=f"Rank Math write failed with HTTP {write_resp.status_code}.",
                )

            # Mandatory authenticated `context=edit` read-back verification.
            readback_resp = await client.get(
                f"{self.base_url}/wp-json/wp/v2/posts/{wp_post_id}",
                params={"context": "edit"},
            )
            if readback_resp.status_code in (401, 403):
                return RankMathSyncResult(
                    ok=False,
                    verified=False,
                    strategy_used=strategy_used,
                    submitted_keys=submitted_keys,
                    error_code="rankmath_auth_failed",
                    message=(
                        f"Rank Math read-back rejected with HTTP {readback_resp.status_code}."
                    ),
                )
            if readback_resp.status_code >= 400:
                return RankMathSyncResult(
                    ok=False,
                    verified=False,
                    strategy_used=strategy_used,
                    submitted_keys=submitted_keys,
                    error_code="rankmath_readback_failed",
                    message=(f"Rank Math read-back failed with HTTP {readback_resp.status_code}."),
                )

            payload = readback_resp.json()
            observed_meta = payload.get("meta") if isinstance(payload, dict) else None
            if not isinstance(observed_meta, dict):
                return RankMathSyncResult(
                    ok=False,
                    verified=False,
                    strategy_used=strategy_used,
                    submitted_keys=submitted_keys,
                    error_code="rankmath_readback_mismatch",
                    message=(
                        "WordPress context=edit response did not expose `meta`; "
                        "cannot verify Rank Math persistence."
                    ),
                )

            mismatches = verify_rankmath_readback(
                submitted_meta=filtered_meta,
                observed_meta=observed_meta,
            )
            if mismatches:
                return RankMathSyncResult(
                    ok=False,
                    verified=False,
                    strategy_used=strategy_used,
                    submitted_keys=submitted_keys,
                    mismatched_fields=mismatches,
                    error_code="rankmath_readback_mismatch",
                    message=(
                        "Rank Math read-back verification failed for fields: "
                        + ", ".join(sorted(mismatches.keys()))
                    ),
                )

            return RankMathSyncResult(
                ok=True,
                verified=True,
                strategy_used=strategy_used,
                submitted_keys=submitted_keys,
                message="Rank Math metadata written and verified via context=edit read-back.",
            )
        except (SSRFError, httpx.HTTPError, ValueError) as exc:
            return RankMathSyncResult(
                ok=False,
                verified=False,
                strategy_used=strategy_used,
                submitted_keys=submitted_keys,
                error_code="rankmath_sync_error",
                message=f"Rank Math sync failed: {exc}",
            )
        finally:
            if owns:
                await client.aclose()

    async def _post_update_meta(
        self,
        client: httpx.AsyncClient,
        *,
        wp_post_id: str,
        meta: Mapping[str, Any],
    ) -> httpx.Response:
        object_id: int | str = int(wp_post_id) if wp_post_id.isdigit() else wp_post_id
        return await client.post(
            f"{self.base_url}/wp-json/rankmath/v1/updateMeta",
            json={
                "objectType": "post",
                "objectID": object_id,
                "meta": dict(meta),
            },
        )
