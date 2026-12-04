"""Deterministic Persian-first SEO validation, JSON-LD schema, and Rank Math payload builder."""

from __future__ import annotations

import re
from typing import Any

from icpe.repositories.seo import extract_domain  # noqa: F401
from icpe.schemas.seo import (
    ExternalLinkItem,
    InternalLinkItem,
    RobotsDirective,
    SeoValidationCheck,
    SeoValidationReport,
)

_ARABIC_TO_PERSIAN = str.maketrans(
    {
        "ي": "ی",
        "ك": "ک",
        "ة": "ه",
        "أ": "ا",
        "إ": "ا",
        "ؤ": "و",
        "ئ": "ی",
    }
)
_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_WHITESPACE_RE = re.compile(r"\s+")
_SLUG_INVALID_RE = re.compile(r"[^\w\u0600-\u06FF-]+", re.UNICODE)
_MULTI_DASH_RE = re.compile(r"-{2,}")


def normalize_seo_text(text: str) -> str:
    """Normalize Persian/Arabic variants, ZWNJ, diacritics, and case for matching."""
    cleaned = text.translate(_ARABIC_TO_PERSIAN)
    cleaned = _DIACRITICS_RE.sub("", cleaned)
    cleaned = cleaned.replace("\u200c", " ").replace("\u200f", "").replace("\u200e", "")
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip().lower()
    return cleaned


def normalize_slug(raw: str, *, fallback_title: str = "") -> str:
    """Produce a clean URL slug preserving Persian/Unicode letters and ASCII alphanumerics."""
    candidate = (raw or fallback_title).strip().translate(_ARABIC_TO_PERSIAN)
    candidate = _DIACRITICS_RE.sub("", candidate)
    candidate = candidate.replace("\u200c", "-").replace("_", "-")
    candidate = _WHITESPACE_RE.sub("-", candidate)
    candidate = _SLUG_INVALID_RE.sub("-", candidate)
    candidate = _MULTI_DASH_RE.sub("-", candidate).strip("-").lower()
    if len(candidate) > 255:
        candidate = candidate[:255].rstrip("-")
    return candidate


def _extract_article_text_parts(blocks: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """Return (intro_text, headings_text) from canonical Gutenberg blocks."""
    paragraphs: list[str] = []
    headings: list[str] = []
    for block in blocks:
        btype = block.get("type")
        if btype == "core/heading":
            content = str(block.get("content", "")).strip()
            if content:
                headings.append(content)
        elif btype == "core/paragraph":
            content = str(block.get("content", "")).strip()
            if content:
                paragraphs.append(content)
        elif btype == "core/list":
            items = block.get("items") or []
            if isinstance(items, list):
                paragraphs.extend(str(item).strip() for item in items if str(item).strip())

    words: list[str] = []
    for p in paragraphs:
        words.extend(p.split())
        if len(words) >= 150:
            break
    intro_text = " ".join(words[:150])
    return intro_text, headings


def build_article_schema_json(
    *,
    seo_title: str,
    meta_description: str,
    slug: str,
    language: str,
    focus_keyword: str,
    secondary_keywords: list[str],
    word_count: int,
    site_url: str | None = None,
    site_name: str | None = None,
    canonical_url: str | None = None,
    faq_items: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build deterministic Schema.org JSON-LD @graph for an Article."""
    base_url = site_url.rstrip("/") if site_url else ""
    resolved_url = canonical_url or (f"{base_url}/{slug}" if base_url and slug else None)
    keywords = [kw.strip() for kw in [focus_keyword, *secondary_keywords] if kw and kw.strip()]

    article_node: dict[str, Any] = {
        "@type": "Article",
        "headline": seo_title.strip(),
        "description": meta_description.strip(),
        "inLanguage": language or "fa",
        "wordCount": max(0, int(word_count)),
    }
    if keywords:
        article_node["keywords"] = keywords
    if resolved_url:
        article_node["url"] = resolved_url
        article_node["mainEntityOfPage"] = {"@type": "WebPage", "@id": resolved_url}
    if site_name:
        article_node["publisher"] = {"@type": "Organization", "name": site_name}

    graph: list[dict[str, Any]] = [article_node]

    breadcrumb_items: list[dict[str, Any]] = []
    if base_url:
        breadcrumb_items.append(
            {
                "@type": "ListItem",
                "position": 1,
                "name": site_name or "Home",
                "item": base_url,
            }
        )
    if resolved_url:
        breadcrumb_items.append(
            {
                "@type": "ListItem",
                "position": len(breadcrumb_items) + 1,
                "name": seo_title.strip(),
                "item": resolved_url,
            }
        )
    if breadcrumb_items:
        graph.append({"@type": "BreadcrumbList", "itemListElement": breadcrumb_items})

    if faq_items:
        main_entities: list[dict[str, Any]] = []
        for item in faq_items:
            q = (item.get("question") or "").strip()
            a = (item.get("answer") or "").strip()
            if q and a:
                main_entities.append(
                    {
                        "@type": "Question",
                        "name": q,
                        "acceptedAnswer": {"@type": "Answer", "text": a},
                    }
                )
        if main_entities:
            graph.append({"@type": "FAQPage", "mainEntity": main_entities})

    return {"@context": "https://schema.org", "@graph": graph}


def build_rank_math_payload(
    *,
    seo_title: str,
    meta_description: str,
    slug: str,
    canonical_url: str | None,
    robots: RobotsDirective,
    focus_keyword: str,
    secondary_keywords: list[str],
    seo_score: int,
    schema_json: dict[str, Any],
) -> dict[str, Any]:
    """Build Rank Math REST/meta handoff payload aligned with ADR-003."""
    all_keywords = [kw.strip() for kw in [focus_keyword, *secondary_keywords] if kw and kw.strip()]
    robots_list = [
        "index" if robots.index else "noindex",
        "follow" if robots.follow else "nofollow",
    ]
    return {
        "rank_math_title": seo_title.strip(),
        "rank_math_description": meta_description.strip(),
        "rank_math_focus_keyword": ", ".join(all_keywords),
        "rank_math_canonical_url": canonical_url,
        "rank_math_robots": robots_list,
        "rank_math_seo_score": seo_score,
        "slug": slug,
        "schema_json_ld": schema_json,
    }


def validate_seo_enrichment(
    *,
    seo_title: str,
    meta_description: str,
    slug: str,
    focus_keyword: str,
    blocks: list[dict[str, Any]],
    internal_links: list[InternalLinkItem],
    external_links: list[ExternalLinkItem],
    schema_json: dict[str, Any],
) -> SeoValidationReport:
    """Run deterministic Persian-first SEO validation and compute a 0-100 score."""
    checks: list[SeoValidationCheck] = []
    title_clean = seo_title.strip()
    title_len = len(title_clean)
    desc_clean = meta_description.strip()
    desc_len = len(desc_clean)
    slug_clean = slug.strip()
    norm_kw = normalize_seo_text(focus_keyword)

    # 1. SEO Title length (12)
    if title_len == 0 or title_len < 15 or title_len > 75:
        checks.append(
            SeoValidationCheck(
                code="seo_title_length",
                label="طول عنوان سئو",
                status="fail",
                score_awarded=0,
                max_score=12,
                message=f"طول عنوان سئو ({title_len} کاراکتر) باید بین ۱۵ تا ۷۵ کاراکتر باشد.",
            )
        )
    elif 30 <= title_len <= 65:
        checks.append(
            SeoValidationCheck(
                code="seo_title_length",
                label="طول عنوان سئو",
                status="pass",
                score_awarded=12,
                max_score=12,
                message=f"طول عنوان سئو ({title_len} کاراکتر) در بازه بهینه ۳۰ تا ۶۵ است.",
            )
        )
    else:
        checks.append(
            SeoValidationCheck(
                code="seo_title_length",
                label="طول عنوان سئو",
                status="warn",
                score_awarded=8,
                max_score=12,
                message=(
                    f"طول عنوان سئو ({title_len} کاراکتر) قابل قبول است؛ بازه ۳۰ تا ۶۵ بهینه است."
                ),
            )
        )

    # 2. Meta description length (12)
    if desc_len == 0 or desc_len < 70 or desc_len > 180:
        checks.append(
            SeoValidationCheck(
                code="meta_description_length",
                label="طول توضیحات متا",
                status="fail",
                score_awarded=0,
                max_score=12,
                message=f"طول توضیحات متا ({desc_len} کاراکتر) باید بین ۷۰ تا ۱۸۰ کاراکتر باشد.",
            )
        )
    elif 110 <= desc_len <= 160:
        checks.append(
            SeoValidationCheck(
                code="meta_description_length",
                label="طول توضیحات متا",
                status="pass",
                score_awarded=12,
                max_score=12,
                message=f"طول توضیحات متا ({desc_len} کاراکتر) در بازه بهینه ۱۱۰ تا ۱۶۰ است.",
            )
        )
    else:
        checks.append(
            SeoValidationCheck(
                code="meta_description_length",
                label="طول توضیحات متا",
                status="warn",
                score_awarded=8,
                max_score=12,
                message=(
                    f"طول توضیحات متا ({desc_len} کاراکتر) قابل قبول است؛ ۱۱۰ تا ۱۶۰ بهینه است."
                ),
            )
        )

    # 3. Slug validation (10)
    normalized_slug = normalize_slug(slug_clean)
    if not slug_clean or slug_clean != normalized_slug or " " in slug_clean:
        checks.append(
            SeoValidationCheck(
                code="slug_valid",
                label="ساختار نامک (Slug)",
                status="fail",
                score_awarded=0,
                max_score=10,
                message="نامک باید غیرخالی، بدون فاصله و دارای ساختار استاندارد URL باشد.",
            )
        )
    elif len(slug_clean) > 100:
        checks.append(
            SeoValidationCheck(
                code="slug_valid",
                label="ساختار نامک (Slug)",
                status="warn",
                score_awarded=6,
                max_score=10,
                message="نامک معتبر است اما بهتر است کوتاه‌تر از ۱۰۰ کاراکتر باشد.",
            )
        )
    else:
        checks.append(
            SeoValidationCheck(
                code="slug_valid",
                label="ساختار نامک (Slug)",
                status="pass",
                score_awarded=10,
                max_score=10,
                message="ساختار نامک استاندارد و بهینه است.",
            )
        )

    # 4. Focus keyword present (10)
    if not norm_kw:
        checks.append(
            SeoValidationCheck(
                code="focus_keyword_present",
                label="کلیدواژه کانونی",
                status="fail",
                score_awarded=0,
                max_score=10,
                message="کلیدواژه کانونی مشخص نشده است.",
            )
        )
    else:
        checks.append(
            SeoValidationCheck(
                code="focus_keyword_present",
                label="کلیدواژه کانونی",
                status="pass",
                score_awarded=10,
                max_score=10,
                message="کلیدواژه کانونی تنظیم شده است.",
            )
        )

    # 5. Focus keyword in SEO title (10)
    norm_title = normalize_seo_text(title_clean)
    if norm_kw and norm_kw in norm_title:
        checks.append(
            SeoValidationCheck(
                code="focus_keyword_in_title",
                label="کلیدواژه کانونی در عنوان",
                status="pass",
                score_awarded=10,
                max_score=10,
                message="کلیدواژه کانونی در عنوان سئو وجود دارد.",
            )
        )
    else:
        checks.append(
            SeoValidationCheck(
                code="focus_keyword_in_title",
                label="کلیدواژه کانونی در عنوان",
                status="warn",
                score_awarded=0,
                max_score=10,
                message="توصیه می‌شود کلیدواژه کانونی در عنوان سئو قرار گیرد.",
            )
        )

    intro_text, headings = _extract_article_text_parts(blocks)

    # 6. Focus keyword in intro (10)
    if norm_kw and norm_kw in normalize_seo_text(intro_text):
        checks.append(
            SeoValidationCheck(
                code="focus_keyword_in_intro",
                label="کلیدواژه کانونی در مقدمه",
                status="pass",
                score_awarded=10,
                max_score=10,
                message="کلیدواژه کانونی در ۱۵۰ کلمه ابتدایی مقاله حضور دارد.",
            )
        )
    else:
        checks.append(
            SeoValidationCheck(
                code="focus_keyword_in_intro",
                label="کلیدواژه کانونی در مقدمه",
                status="warn",
                score_awarded=0,
                max_score=10,
                message="توصیه می‌شود کلیدواژه کانونی در پاراگراف‌های ابتدایی ذکر شود.",
            )
        )

    # 7. Focus keyword in headings (8)
    if norm_kw and any(norm_kw in normalize_seo_text(h) for h in headings):
        checks.append(
            SeoValidationCheck(
                code="focus_keyword_in_headings",
                label="کلیدواژه کانونی در تیترها",
                status="pass",
                score_awarded=8,
                max_score=8,
                message="کلیدواژه کانونی در حداقل یکی از تیترهای فرعی استفاده شده است.",
            )
        )
    else:
        checks.append(
            SeoValidationCheck(
                code="focus_keyword_in_headings",
                label="کلیدواژه کانونی در تیترها",
                status="warn",
                score_awarded=0,
                max_score=8,
                message="توصیه می‌شود کلیدواژه کانونی در یکی از تیترهای H2/H3/H4 بیاید.",
            )
        )

    # 8. Internal links coverage (10)
    approved_internal = [
        lnk for lnk in internal_links if lnk.approval_status in ("auto_approved", "approved")
    ]
    if approved_internal:
        checks.append(
            SeoValidationCheck(
                code="internal_links_coverage",
                label="پوشش لینک داخلی",
                status="pass",
                score_awarded=10,
                max_score=10,
                message=f"{len(approved_internal)} لینک داخلی تأییدشده ثبت شده است.",
            )
        )
    else:
        checks.append(
            SeoValidationCheck(
                code="internal_links_coverage",
                label="پوشش لینک داخلی",
                status="warn",
                score_awarded=0,
                max_score=10,
                message="حداقل یک لینک داخلی مرتبط برای تقویت ساختار سایت پیشنهاد می‌شود.",
            )
        )

    # 9. Link human-approval gate (10)
    pending_internal = sum(1 for lnk in internal_links if lnk.approval_status == "pending")
    pending_external = sum(1 for lnk in external_links if lnk.approval_status == "pending")
    total_pending = pending_internal + pending_external
    if total_pending > 0:
        checks.append(
            SeoValidationCheck(
                code="link_approvals_complete",
                label="بررسی انسانی لینک‌ها",
                status="fail",
                score_awarded=0,
                max_score=10,
                message=f"{total_pending} لینک پیشنهادی هنوز در انتظار تأیید یا رد ویراستار است.",
            )
        )
    else:
        checks.append(
            SeoValidationCheck(
                code="link_approvals_complete",
                label="بررسی انسانی لینک‌ها",
                status="pass",
                score_awarded=10,
                max_score=10,
                message="تمامی لینک‌های داخلی و خارجی تعیین‌تکلیف شده‌اند.",
            )
        )

    # 10. Schema JSON-LD validation (8)
    graph = schema_json.get("@graph") if isinstance(schema_json, dict) else None
    has_article_node = isinstance(graph, list) and any(
        isinstance(node, dict)
        and node.get("@type") in ("Article", "BlogPosting")
        and bool(str(node.get("headline", "")).strip())
        for node in graph
    )
    if (
        isinstance(schema_json, dict)
        and schema_json.get("@context") == "https://schema.org"
        and has_article_node
    ):
        checks.append(
            SeoValidationCheck(
                code="schema_valid",
                label="اسکیما و داده‌های ساختاریافته",
                status="pass",
                score_awarded=8,
                max_score=8,
                message="داده‌های ساختاریافته JSON-LD معتبر است.",
            )
        )
    else:
        checks.append(
            SeoValidationCheck(
                code="schema_valid",
                label="اسکیما و داده‌های ساختاریافته",
                status="fail",
                score_awarded=0,
                max_score=8,
                message="داده‌های ساختاریافته JSON-LD معتبر نیست یا گره Article ندارد.",
            )
        )

    score = sum(c.score_awarded for c in checks)
    passed = all(c.status != "fail" for c in checks)
    return SeoValidationReport(score=score, passed=passed, checks=checks)
