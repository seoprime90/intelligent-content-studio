"""Read-only WordPress REST API & Rank Math metadata adapter."""

from __future__ import annotations

import html
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

from icpe.integrations.interfaces import ConnectionCheckResult
from icpe.repositories.content import DiscoveredPageInput


def _strip_html(raw: str | None) -> str:
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "html.parser")
    return html.unescape(soup.get_text(" ", strip=True))


def _parse_wp_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt
    except ValueError:
        return None


def parse_rankmath_head_html(head_html: str) -> dict[str, Any]:
    """Parse Rank Math's `/wp-json/rankmath/v1/getHead` HTML payload."""
    soup = BeautifulSoup(head_html, "html.parser")
    meta_out: dict[str, Any] = {}

    title_tag = soup.find("title")
    if title_tag and title_tag.text.strip():
        meta_out["seo_title"] = title_tag.text.strip()

    desc_tag = soup.find("meta", attrs={"name": "description"})
    if desc_tag and desc_tag.get("content"):
        meta_out["seo_description"] = str(desc_tag["content"]).strip()

    canonical_tag = soup.find("link", attrs={"rel": "canonical"})
    if canonical_tag and canonical_tag.get("href"):
        meta_out["canonical_url"] = str(canonical_tag["href"]).strip()

    robots_tag = soup.find("meta", attrs={"name": "robots"})
    if robots_tag and robots_tag.get("content"):
        meta_out["robots"] = str(robots_tag["content"]).strip()

    return meta_out


class WordPressRestAdapter:
    """Strictly read-only WordPress REST API v2 + Rank Math metadata adapter."""

    def __init__(
        self,
        *,
        base_url: str,
        username: str = "",
        app_password: str = "",
        use_rest_meta: bool = True,
        use_get_head_fallback: bool = True,
        verify_ssl: bool = True,
        timeout_seconds: float = 20.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.username = username
        self.app_password = app_password
        self.use_rest_meta = use_rest_meta
        self.use_get_head_fallback = use_get_head_fallback
        self.verify_ssl = verify_ssl
        self.timeout_seconds = timeout_seconds
        self._external_client = client

    def _auth(self) -> tuple[str, str] | None:
        if self.username and self.app_password:
            return (self.username, self.app_password)
        return None

    async def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._external_client is not None:
            return self._external_client, False
        client = httpx.AsyncClient(
            base_url=self.base_url,
            auth=self._auth(),
            verify=self.verify_ssl,
            timeout=self.timeout_seconds,
            headers={"Accept": "application/json", "User-Agent": "ICPE-SEO-Bot/0.1"},
        )
        return client, True

    async def test_connection(self) -> ConnectionCheckResult:
        client, owns = await self._get_client()
        try:
            if self._auth() is not None:
                resp = await client.get(f"{self.base_url}/wp-json/wp/v2/users/me")
                if resp.status_code == 200:
                    data = resp.json()
                    return ConnectionCheckResult(
                        ok=True,
                        provider="wordpress",
                        message="Authenticated WordPress REST connection verified",
                        details={"user": data.get("name", self.username), "auth": "app_password"},
                    )
                if resp.status_code in (401, 403):
                    return ConnectionCheckResult(
                        ok=False,
                        provider="wordpress",
                        message=f"WordPress authentication failed (HTTP {resp.status_code})",
                        details={"status_code": resp.status_code},
                    )
            root_resp = await client.get(f"{self.base_url}/wp-json/wp/v2/types")
            if root_resp.status_code == 200:
                return ConnectionCheckResult(
                    ok=True,
                    provider="wordpress",
                    message="Public WordPress REST API reachable (no credentials)",
                    details={"auth": "public_readonly"},
                )
            return ConnectionCheckResult(
                ok=False,
                provider="wordpress",
                message=f"Unexpected WordPress REST status HTTP {root_resp.status_code}",
                details={"status_code": root_resp.status_code},
            )
        except httpx.HTTPError as exc:
            return ConnectionCheckResult(
                ok=False,
                provider="wordpress",
                message=f"WordPress connection error: {exc}",
                details={},
            )
        finally:
            if owns:
                await client.aclose()

    async def _fetch_rankmath_get_head(
        self, client: httpx.AsyncClient, page_url: str
    ) -> dict[str, Any]:
        try:
            resp = await client.get(
                f"{self.base_url}/wp-json/rankmath/v1/getHead",
                params={"url": page_url},
            )
            if resp.status_code != 200:
                return {}
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("success") and payload.get("head"):
                return parse_rankmath_head_html(str(payload["head"]))
        except (httpx.HTTPError, ValueError):
            return {}
        return {}

    async def _fetch_type(
        self,
        client: httpx.AsyncClient,
        *,
        endpoint: str,
        content_type: str,
        include_drafts: bool,
    ) -> list[DiscoveredPageInput]:
        items: list[DiscoveredPageInput] = []
        page_num = 1
        statuses = (
            "publish,draft,pending,private,future"
            if (include_drafts and self._auth())
            else "publish"
        )
        context = "edit" if (include_drafts and self._auth()) else "view"

        while True:
            params: dict[str, str | int] = {
                "per_page": 100,
                "page": page_num,
                "_embed": "wp:term",
                "status": statuses,
            }
            if context == "edit":
                params["context"] = "edit"

            resp = await client.get(f"{self.base_url}/wp-json/wp/v2/{endpoint}", params=params)
            if resp.status_code == 400 and page_num > 1:
                break
            resp.raise_for_status()
            rows = resp.json()
            if not isinstance(rows, list) or not rows:
                break

            for row in rows:
                if not isinstance(row, dict):
                    continue
                link = str(row.get("link") or "")
                if not link:
                    continue
                title_obj = row.get("title") or {}
                title = _strip_html(
                    title_obj.get("rendered") if isinstance(title_obj, dict) else str(title_obj)
                )
                excerpt_obj = row.get("excerpt") or {}
                excerpt = _strip_html(
                    excerpt_obj.get("rendered") if isinstance(excerpt_obj, dict) else ""
                )

                categories: list[str] = []
                tags: list[str] = []
                embedded = row.get("_embedded") or {}
                for term_group in embedded.get("wp:term", []) or []:
                    if not isinstance(term_group, list):
                        continue
                    for term in term_group:
                        if not isinstance(term, dict):
                            continue
                        tax = term.get("taxonomy")
                        name = str(term.get("name") or "").strip()
                        if not name:
                            continue
                        if tax == "category":
                            categories.append(name)
                        elif tax == "post_tag":
                            tags.append(name)

                # Tier 1: Rank Math fields in WP REST `meta`
                raw_meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
                rm_meta: dict[str, Any] = {}
                focus_kw: str | None = None
                rm_source = "none"

                if self.use_rest_meta and raw_meta:
                    for key in (
                        "rank_math_focus_keyword",
                        "rank_math_title",
                        "rank_math_description",
                        "rank_math_canonical_url",
                        "rank_math_robots",
                        "rank_math_seo_score",
                    ):
                        if key in raw_meta and raw_meta[key] not in (None, ""):
                            rm_meta[key] = raw_meta[key]
                    if "rank_math_focus_keyword" in rm_meta:
                        # Rank Math stores comma-separated focus keywords; first is primary
                        fk_raw = str(rm_meta["rank_math_focus_keyword"]).split(",")[0].strip()
                        focus_kw = fk_raw or None
                    if rm_meta:
                        rm_source = "rest_meta"

                # Tier 2: Rank Math getHead fallback for SEO title/desc/canonical
                if self.use_get_head_fallback and not rm_meta.get("rank_math_description"):
                    head_meta = await self._fetch_rankmath_get_head(client, link)
                    if head_meta:
                        rm_meta.update(head_meta)
                        if rm_source == "none":
                            rm_source = "get_head"

                canonical_url = (
                    rm_meta.get("rank_math_canonical_url") or rm_meta.get("canonical_url") or link
                )
                meta_description = (
                    rm_meta.get("rank_math_description")
                    or rm_meta.get("seo_description")
                    or (excerpt[:320] if excerpt else None)
                )
                if rm_source == "none" and meta_description:
                    rm_source = "wp_fallback"

                items.append(
                    DiscoveredPageInput(
                        external_id=str(row["id"]),
                        content_type=content_type,
                        wp_status=str(row.get("status") or "publish"),
                        url=link,
                        canonical_url=str(canonical_url) if canonical_url else None,
                        slug=f"/{quote(str(row.get('slug') or '').strip('/'), safe='/-_')}"
                        if row.get("slug")
                        else "/",
                        title=title or str(row.get("slug") or f"{content_type}-{row['id']}"),
                        meta_description=meta_description,
                        excerpt=excerpt or None,
                        categories=categories,
                        tags=tags,
                        published_at=_parse_wp_dt(row.get("date_gmt") or row.get("date")),
                        modified_at=_parse_wp_dt(row.get("modified_gmt") or row.get("modified")),
                        focus_keyword=focus_kw,
                        rank_math_meta=rm_meta,
                        rankmath_source=rm_source,
                    )
                )

            total_pages = int(resp.headers.get("X-WP-TotalPages", "1"))
            if page_num >= total_pages:
                break
            page_num += 1

        return items

    async def fetch_content(self, *, include_drafts: bool = False) -> list[DiscoveredPageInput]:
        client, owns = await self._get_client()
        try:
            posts = await self._fetch_type(
                client, endpoint="posts", content_type="post", include_drafts=include_drafts
            )
            pages = await self._fetch_type(
                client, endpoint="pages", content_type="page", include_drafts=include_drafts
            )
            return [*posts, *pages]
        finally:
            if owns:
                await client.aclose()
