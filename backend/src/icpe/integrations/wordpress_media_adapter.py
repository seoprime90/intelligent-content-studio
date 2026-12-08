"""WordPress `/wp/v2/media` REST API v2 adapter with SSRF & DNS-pinning protection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import httpx

from icpe.config import get_settings
from icpe.security.network import SSRFError, build_ssrf_safe_async_client, validate_outbound_url

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_ALLOWED_IMAGE_MIME_PREFIX = "image/"


def _sanitize_upload_filename(filename: str, *, content_type: str) -> str:
    """Return a safe basename without path separators or header-injection characters."""
    base = filename.replace("\\", "/").split("/")[-1].strip()
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        ext = "webp" if "webp" in content_type else ("png" if "png" in content_type else "jpg")
        return f"media.{ext}"
    return cleaned[:120]


def _validate_numeric_media_id(wp_media_id: str) -> str:
    cleaned = str(wp_media_id).strip()
    if not cleaned or not cleaned.isdigit():
        raise ValueError(f"Invalid WordPress media ID: {wp_media_id!r}. Must be numeric.")
    return cleaned


def _extract_rendered_or_raw(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("raw") or value.get("rendered") or "")
    return str(value or "")


@dataclass(frozen=True, slots=True)
class WordPressMediaUploadResult:
    """Result returned by WordPress `POST /wp-json/wp/v2/media`."""

    wp_media_id: str
    source_url: str
    mime_type: str
    media_type: str
    title_raw: str
    alt_text: str
    caption_raw: str
    link: str | None


@dataclass(frozen=True, slots=True)
class WordPressRemoteMediaState:
    """Remote WordPress media item observed from `GET /wp-json/wp/v2/media/{id}?context=edit`."""

    wp_media_id: str
    source_url: str
    mime_type: str
    media_type: str
    title_raw: str
    alt_text: str
    caption_raw: str
    link: str | None


class WordPressMediaAdapter:
    """SSRF-guarded WordPress REST `/wp/v2/media` upload and read-back verification adapter."""

    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        app_password: str,
        verify_ssl: bool = True,
        timeout_seconds: float = 30.0,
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
            headers={"Accept": "application/json", "User-Agent": "ICPE-MediaSync/0.1"},
            egress_proxy_url=self.egress_proxy_url,
            pre_resolve_dns=False,
        )
        return client, True

    def _validate_source_url(self, source_url: str) -> str:
        cleaned = source_url.strip()
        if not cleaned:
            raise ValueError("WordPress media response is missing 'source_url'.")
        validate_outbound_url(cleaned, icpe_env=self.icpe_env)
        return cleaned

    def _parse_media_payload(
        self, payload: dict[str, Any], *, require_image: bool = True
    ) -> WordPressRemoteMediaState:
        raw_id = payload.get("id")
        if raw_id is None:
            raise ValueError("Unexpected WordPress media payload: missing 'id'.")
        wp_media_id = _validate_numeric_media_id(str(raw_id))
        source_url = self._validate_source_url(str(payload.get("source_url") or ""))
        mime_type = str(payload.get("mime_type") or "").strip().lower()
        media_type = str(payload.get("media_type") or "").strip().lower()
        if require_image:
            if media_type and media_type != "image":
                raise ValueError(
                    f"WordPress media {wp_media_id} has unexpected media_type '{media_type}'."
                )
            if mime_type and not mime_type.startswith(_ALLOWED_IMAGE_MIME_PREFIX):
                raise ValueError(
                    f"WordPress media {wp_media_id} has non-image mime_type '{mime_type}'."
                )
        return WordPressRemoteMediaState(
            wp_media_id=wp_media_id,
            source_url=source_url,
            mime_type=mime_type,
            media_type=media_type or "image",
            title_raw=_extract_rendered_or_raw(payload.get("title")),
            alt_text=str(payload.get("alt_text") or ""),
            caption_raw=_extract_rendered_or_raw(payload.get("caption")),
            link=str(payload["link"]) if payload.get("link") else None,
        )

    async def upload_media(
        self,
        *,
        filename: str,
        content_type: str,
        data: bytes,
        title: str = "",
        alt_text: str = "",
        caption: str = "",
    ) -> WordPressMediaUploadResult:
        """Upload image bytes to `POST /wp-json/wp/v2/media` via `SSRFNetworkBackend`."""
        if not data:
            raise ValueError("Cannot upload empty media payload to WordPress.")
        safe_name = _sanitize_upload_filename(filename, content_type=content_type)
        form_data: dict[str, str] = {}
        if title.strip():
            form_data["title"] = title.strip()
        if alt_text.strip():
            form_data["alt_text"] = alt_text.strip()
        if caption.strip():
            form_data["caption"] = caption.strip()

        client, owns = await self._get_client()
        try:
            resp = await client.post(
                f"{self.base_url}/wp-json/wp/v2/media",
                files={"file": (safe_name, data, content_type)},
                data=form_data or None,
            )
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                raise ValueError("Unexpected WordPress media upload response payload.")
            parsed = self._parse_media_payload(payload, require_image=True)
            return WordPressMediaUploadResult(
                wp_media_id=parsed.wp_media_id,
                source_url=parsed.source_url,
                mime_type=parsed.mime_type,
                media_type=parsed.media_type,
                title_raw=parsed.title_raw,
                alt_text=parsed.alt_text,
                caption_raw=parsed.caption_raw,
                link=parsed.link,
            )
        finally:
            if owns:
                await client.aclose()

    async def get_media_edit_context(self, *, wp_media_id: str) -> WordPressRemoteMediaState | None:
        """Fetch `GET /wp-json/wp/v2/media/{id}?context=edit` for read-back verification."""
        safe_id = _validate_numeric_media_id(wp_media_id)
        client, owns = await self._get_client()
        try:
            resp = await client.get(
                f"{self.base_url}/wp-json/wp/v2/media/{safe_id}",
                params={"context": "edit"},
            )
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict) or "id" not in payload:
                raise ValueError("Unexpected WordPress media read-back payload.")
            return self._parse_media_payload(payload, require_image=True)
        except SSRFError:
            raise
        finally:
            if owns:
                await client.aclose()
