"""Draft-only WordPress REST API v2 write adapter with SSRF protection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from icpe.config import get_settings
from icpe.security.network import build_ssrf_safe_async_client


@dataclass(frozen=True, slots=True)
class WordPressRemotePostState:
    """Remote WordPress post state observed from `GET ...?context=edit`."""

    wp_post_id: str
    wp_post_type: str
    remote_status: str
    remote_modified_gmt: str | None
    title_raw: str
    content_raw: str
    slug: str
    wp_preview_url: str | None
    wp_edit_url: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class WordPressDraftWriteResult:
    """Result returned by WordPress after creating or updating a draft."""

    wp_post_id: str
    wp_post_type: str
    remote_status: str
    remote_modified_gmt: str | None
    wp_edit_url: str
    wp_preview_url: str | None
    meta: dict[str, Any] = field(default_factory=dict)


def _endpoint_for_post_type(wp_post_type: str) -> str:
    """Allowlist only standard WordPress posts (`post` / `posts`); reject all other types."""
    if not isinstance(wp_post_type, str) or any(
        ch in wp_post_type for ch in ("/", "\\", "%", "?", "#")
    ):
        raise ValueError(
            f"Unsupported WordPress post type: {wp_post_type!r}. Only 'post' is permitted."
        )
    cleaned = wp_post_type.strip().lower()
    if cleaned in ("post", "posts"):
        return "posts"
    raise ValueError(
        f"Unsupported WordPress post type: {wp_post_type!r}. Only 'post' is permitted."
    )


class WordPressDraftAdapter:
    """Strict draft-only WordPress REST write adapter protected by SSRF & DNS-pinning."""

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
            headers={"Accept": "application/json", "User-Agent": "ICPE-Publisher/0.1"},
            egress_proxy_url=self.egress_proxy_url,
            pre_resolve_dns=False,
        )
        return client, True

    def _edit_url(self, wp_post_id: str) -> str:
        return f"{self.base_url}/wp-admin/post.php?post={wp_post_id}&action=edit"

    def _parse_remote_state(
        self, data: dict[str, Any], *, wp_post_type: str
    ) -> WordPressRemotePostState:
        wp_post_id = str(data["id"])
        title_obj = data.get("title")
        title_raw = (
            str(title_obj.get("raw") or title_obj.get("rendered") or "")
            if isinstance(title_obj, dict)
            else str(title_obj or "")
        )
        content_obj = data.get("content")
        content_raw = (
            str(content_obj.get("raw") or content_obj.get("rendered") or "")
            if isinstance(content_obj, dict)
            else str(content_obj or "")
        )
        raw_meta = data.get("meta")
        meta = dict(raw_meta) if isinstance(raw_meta, dict) else {}
        actual_post_type = str(data.get("type") or wp_post_type)
        return WordPressRemotePostState(
            wp_post_id=wp_post_id,
            wp_post_type=actual_post_type,
            remote_status=str(data.get("status") or ""),
            remote_modified_gmt=(
                str(data["modified_gmt"]) if data.get("modified_gmt") is not None else None
            ),
            title_raw=title_raw,
            content_raw=content_raw,
            slug=str(data.get("slug") or ""),
            wp_preview_url=str(data["link"]) if data.get("link") else None,
            wp_edit_url=self._edit_url(wp_post_id),
            meta=meta,
        )

    async def get_post_edit_context(
        self, *, wp_post_id: str, wp_post_type: str = "post"
    ) -> WordPressRemotePostState | None:
        """Fetch remote post state using `context=edit` for pre/post-update verification."""
        endpoint = _endpoint_for_post_type(wp_post_type)
        client, owns = await self._get_client()
        try:
            resp = await client.get(
                f"{self.base_url}/wp-json/wp/v2/{endpoint}/{wp_post_id}",
                params={"context": "edit"},
            )
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict) or "id" not in payload:
                raise ValueError("Unexpected WordPress post payload.")
            return self._parse_remote_state(payload, wp_post_type=wp_post_type)
        finally:
            if owns:
                await client.aclose()

    async def find_draft_by_correlation_meta(
        self,
        *,
        idempotency_key: str,
        wp_post_type: str = "post",
        max_pages: int = 50,
    ) -> WordPressRemotePostState | None:
        """Paginate through all WordPress drafts to find `_icpe_idempotency_key`.

        Fails closed (raises `ValueError` or `httpx.HTTPError`) if any page fails, returns an
        unexpected payload, or exceeds `max_pages` without completing pagination.
        """
        endpoint = _endpoint_for_post_type(wp_post_type)
        per_page = 100
        client, owns = await self._get_client()
        try:
            page_num = 1
            while True:
                resp = await client.get(
                    f"{self.base_url}/wp-json/wp/v2/{endpoint}",
                    params={
                        "status": "draft",
                        "context": "edit",
                        "per_page": per_page,
                        "page": page_num,
                    },
                )
                resp.raise_for_status()
                rows = resp.json()
                if not isinstance(rows, list):
                    raise ValueError("Unexpected WordPress draft list payload.")

                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    meta = row.get("meta")
                    if (
                        isinstance(meta, dict)
                        and str(meta.get("_icpe_idempotency_key") or "") == idempotency_key
                    ):
                        return self._parse_remote_state(row, wp_post_type=wp_post_type)

                raw_total_pages = resp.headers.get("X-WP-TotalPages")
                if raw_total_pages is not None:
                    try:
                        total_pages = int(raw_total_pages)
                    except ValueError as exc:
                        raise ValueError(
                            f"Invalid X-WP-TotalPages header: {raw_total_pages!r}"
                        ) from exc
                    if page_num >= total_pages:
                        return None
                else:
                    if len(rows) < per_page or not rows:
                        return None

                if page_num >= max_pages:
                    raise ValueError(
                        f"Correlation lookup exceeded max_pages={max_pages}; search incomplete."
                    )
                page_num += 1
        finally:
            if owns:
                await client.aclose()

    async def create_draft(
        self,
        *,
        title: str,
        content: str,
        slug: str,
        wp_post_type: str = "post",
        idempotency_key: str,
        article_version: int,
        include_correlation_meta: bool = False,
    ) -> WordPressDraftWriteResult:
        """Create a WordPress post strictly with `status='draft'` (never publish)."""
        endpoint = _endpoint_for_post_type(wp_post_type)
        payload: dict[str, Any] = {
            "title": title,
            "content": content,
            "slug": slug,
            "status": "draft",
        }
        if include_correlation_meta:
            payload["meta"] = {
                "_icpe_idempotency_key": idempotency_key,
                "_icpe_article_version": article_version,
            }

        client, owns = await self._get_client()
        try:
            resp = await client.post(
                f"{self.base_url}/wp-json/wp/v2/{endpoint}",
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict) or "id" not in data:
                raise ValueError("WordPress draft creation response missing post id.")
            state = self._parse_remote_state(data, wp_post_type=wp_post_type)
            return WordPressDraftWriteResult(
                wp_post_id=state.wp_post_id,
                wp_post_type=wp_post_type,
                remote_status=state.remote_status,
                remote_modified_gmt=state.remote_modified_gmt,
                wp_edit_url=state.wp_edit_url,
                wp_preview_url=state.wp_preview_url,
                meta=state.meta,
            )
        finally:
            if owns:
                await client.aclose()

    async def update_draft(
        self,
        *,
        wp_post_id: str,
        wp_post_type: str = "post",
        title: str,
        content: str,
        slug: str,
        article_version: int,
        include_correlation_meta: bool = False,
    ) -> WordPressDraftWriteResult:
        """Update an existing WordPress draft WITHOUT sending a `status` field."""
        endpoint = _endpoint_for_post_type(wp_post_type)
        # Never send `status` on update_draft so ICPE cannot alter/demote publication state.
        payload: dict[str, Any] = {
            "title": title,
            "content": content,
            "slug": slug,
        }
        if include_correlation_meta:
            payload["meta"] = {"_icpe_article_version": article_version}

        client, owns = await self._get_client()
        try:
            resp = await client.post(
                f"{self.base_url}/wp-json/wp/v2/{endpoint}/{wp_post_id}",
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict) or "id" not in data:
                raise ValueError("WordPress draft update response missing post id.")
            state = self._parse_remote_state(data, wp_post_type=wp_post_type)
            return WordPressDraftWriteResult(
                wp_post_id=state.wp_post_id,
                wp_post_type=wp_post_type,
                remote_status=state.remote_status,
                remote_modified_gmt=state.remote_modified_gmt,
                wp_edit_url=state.wp_edit_url,
                wp_preview_url=state.wp_preview_url,
                meta=state.meta,
            )
        finally:
            if owns:
                await client.aclose()
