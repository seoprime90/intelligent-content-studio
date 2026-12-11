"""Read-only WordPress REST API & Rank Math metadata adapter."""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

from icpe.config import get_settings
from icpe.integrations.interfaces import ConnectionCheckResult
from icpe.repositories.content import DiscoveredPageInput
from icpe.security.network import SSRFError, build_ssrf_safe_async_client, redact_sensitive_dict


@dataclass(slots=True)
class WordPressDiscoveredCapabilities:
    """Read-only capability snapshot discovered from a target WordPress site."""

    wp_version: str | None = None
    rest_api_available: bool = False
    gutenberg_supported: bool = False
    post_types: list[dict[str, Any]] = field(default_factory=list)
    categories: list[dict[str, Any]] = field(default_factory=list)
    tags: list[dict[str, Any]] = field(default_factory=list)
    media_upload_supported: bool = False
    rankmath_detected: bool = False
    rankmath_advertised_mode: Literal["rest_meta", "rankmath_api", "none"] = "none"
    rankmath_write_verified: bool = False
    icpe_correlation_meta_advertised: bool = False
    icpe_correlation_meta_verified: bool = False
    discovered_at: datetime = field(default_factory=lambda: datetime.now(UTC))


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
        icpe_env: str | None = None,
        egress_proxy_url: str | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = base_url.strip().rstrip("/")
        self.username = username
        self.app_password = app_password
        self.use_rest_meta = use_rest_meta
        self.use_get_head_fallback = use_get_head_fallback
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
            headers={"Accept": "application/json", "User-Agent": "ICPE-SEO-Bot/0.1"},
            egress_proxy_url=self.egress_proxy_url,
            pre_resolve_dns=False,
        )
        return client, True

    async def test_connection(self) -> ConnectionCheckResult:
        try:
            client, owns = await self._get_client()
        except SSRFError as exc:
            return ConnectionCheckResult(
                ok=False,
                provider="wordpress",
                message=f"WordPress connection blocked by SSRF policy: {exc}",
                details={"error_code": "ssrf_blocked"},
            )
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
        except (SSRFError, httpx.HTTPError) as exc:
            if isinstance(exc, SSRFError):
                return ConnectionCheckResult(
                    ok=False,
                    provider="wordpress",
                    message=f"WordPress connection blocked by SSRF policy: {exc}",
                    details={"error_code": "ssrf_blocked"},
                )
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

    async def discover_capabilities(self) -> WordPressDiscoveredCapabilities:
        """Perform strictly read-only WordPress & Rank Math capability discovery."""
        client, owns = await self._get_client()
        caps = WordPressDiscoveredCapabilities(discovered_at=datetime.now(UTC))
        namespaces: set[str] = set()
        routes: dict[str, Any] = {}

        try:
            # 1. Root REST index (/wp-json/)
            root_resp = await client.get(f"{self.base_url}/wp-json/")
            if root_resp.status_code == 200:
                root_data = root_resp.json()
                if isinstance(root_data, dict):
                    raw_ns = root_data.get("namespaces") or []
                    if isinstance(raw_ns, list):
                        namespaces = {str(n) for n in raw_ns}
                    raw_routes = root_data.get("routes") or {}
                    if isinstance(raw_routes, dict):
                        routes = raw_routes
                    caps.rest_api_available = "wp/v2" in namespaces or bool(routes)
                    raw_ver = root_data.get("wp_version") or root_resp.headers.get("X-WP-Version")
                    if raw_ver:
                        caps.wp_version = str(raw_ver)

            # 2. Post types (/wp-json/wp/v2/types); prefer authenticated context=edit
            # because WordPress omits the `supports` map in default view context.
            types_resp = (
                await client.get(
                    f"{self.base_url}/wp-json/wp/v2/types",
                    params={"context": "edit"},
                )
                if self._auth() is not None
                else await client.get(f"{self.base_url}/wp-json/wp/v2/types")
            )
            if self._auth() is not None and types_resp.status_code in (400, 401, 403):
                # Fall back to default view context when edit context is unavailable/forbidden.
                types_resp = await client.get(f"{self.base_url}/wp-json/wp/v2/types")
            if types_resp.status_code == 200:
                caps.rest_api_available = True
                types_data = types_resp.json()
                if isinstance(types_data, dict):
                    for slug, info in types_data.items():
                        if not isinstance(info, dict):
                            continue
                        supports = info.get("supports")
                        editor_supported: bool | None = (
                            bool(supports.get("editor")) if isinstance(supports, dict) else None
                        )
                        caps.post_types.append(
                            {
                                "slug": str(slug),
                                "name": str(info.get("name") or slug),
                                "rest_base": str(info.get("rest_base") or slug),
                                "editor_supported": editor_supported,
                            }
                        )
                    by_slug = {pt["slug"]: pt for pt in caps.post_types}
                    if "post" in by_slug:
                        caps.gutenberg_supported = by_slug["post"]["editor_supported"] is True
                    elif "page" in by_slug:
                        caps.gutenberg_supported = by_slug["page"]["editor_supported"] is True

            # 3. Categories & Tags (best-effort read-only)
            cats_resp = await client.get(
                f"{self.base_url}/wp-json/wp/v2/categories", params={"per_page": 100}
            )
            if cats_resp.status_code == 200 and isinstance(cats_resp.json(), list):
                caps.categories = [
                    {
                        "id": c.get("id"),
                        "name": str(c.get("name") or ""),
                        "slug": str(c.get("slug") or ""),
                        "count": int(c.get("count") or 0),
                    }
                    for c in cats_resp.json()
                    if isinstance(c, dict)
                ]

            tags_resp = await client.get(
                f"{self.base_url}/wp-json/wp/v2/tags", params={"per_page": 100}
            )
            if tags_resp.status_code == 200 and isinstance(tags_resp.json(), list):
                caps.tags = [
                    {
                        "id": t.get("id"),
                        "name": str(t.get("name") or ""),
                        "slug": str(t.get("slug") or ""),
                        "count": int(t.get("count") or 0),
                    }
                    for t in tags_resp.json()
                    if isinstance(t, dict)
                ]

            # 4. Authenticated capabilities (media upload)
            if self._auth() is not None:
                me_resp = await client.get(
                    f"{self.base_url}/wp-json/wp/v2/users/me", params={"context": "edit"}
                )
                if me_resp.status_code == 200 and isinstance(me_resp.json(), dict):
                    user_caps = me_resp.json().get("capabilities") or {}
                    if isinstance(user_caps, dict):
                        caps.media_upload_supported = bool(user_caps.get("upload_files"))

            # 5. Rank Math & correlation meta read-only schema inspection
            meta_keys: set[str] = set()
            opt_resp = await client.request("OPTIONS", f"{self.base_url}/wp-json/wp/v2/posts")
            if opt_resp.status_code == 200 and isinstance(opt_resp.json(), dict):
                schema = opt_resp.json().get("schema") or {}
                props = schema.get("properties") if isinstance(schema, dict) else {}
                meta_schema = props.get("meta") if isinstance(props, dict) else {}
                meta_props = meta_schema.get("properties") if isinstance(meta_schema, dict) else {}
                if isinstance(meta_props, dict):
                    meta_keys.update(str(k) for k in meta_props)

            if self._auth() is not None and not meta_keys:
                sample_resp = await client.get(
                    f"{self.base_url}/wp-json/wp/v2/posts",
                    params={"per_page": 1, "context": "edit", "status": "publish,draft"},
                )
                if sample_resp.status_code == 200 and isinstance(sample_resp.json(), list):
                    rows = sample_resp.json()
                    if rows and isinstance(rows[0], dict) and isinstance(rows[0].get("meta"), dict):
                        meta_keys.update(str(k) for k in rows[0]["meta"])

            has_rm_rest_meta = any(k.startswith("rank_math_") for k in meta_keys)
            has_rm_namespace = "rankmath/v1" in namespaces or any(
                k.startswith("/rankmath/v1") for k in routes
            )
            if has_rm_rest_meta:
                caps.rankmath_detected = True
                caps.rankmath_advertised_mode = "rest_meta"
            elif has_rm_namespace:
                caps.rankmath_detected = True
                caps.rankmath_advertised_mode = "rankmath_api"
            else:
                caps.rankmath_detected = False
                caps.rankmath_advertised_mode = "none"

            caps.icpe_correlation_meta_advertised = "_icpe_idempotency_key" in meta_keys
            # Read-only discovery never verifies write capability.
            caps.rankmath_write_verified = False
            caps.icpe_correlation_meta_verified = False
            return caps
        finally:
            if owns:
                await client.aclose()

    @staticmethod
    def redact_details(details: dict[str, Any]) -> dict[str, Any]:
        return redact_sensitive_dict(details)
