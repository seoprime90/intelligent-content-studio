"""Deterministic Gutenberg block serialization, HTML tag-balance validation, and word count."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from pydantic import TypeAdapter, ValidationError

from icpe.schemas.articles import (
    CodeBlock,
    FaqBlock,
    GutenbergBlock,
    HeadingBlock,
    ImageBlock,
    ListBlock,
    ParagraphBlock,
    QuoteBlock,
    SeparatorBlock,
    TableBlock,
)
from icpe.security.network import SSRFError, validate_outbound_url

_VOID_HTML_TAGS: frozenset[str] = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
)
_FORBIDDEN_HTML_TAGS: frozenset[str] = frozenset({"script", "iframe", "object", "embed", "style"})
_WP_COMMENT_RE = re.compile(r"<!--\s*(/?)wp:([a-z0-9/-]+)(?:\s+\{.*?\})?\s*(/?)-->")
_BLOCK_ADAPTER: TypeAdapter[GutenbergBlock] = TypeAdapter(GutenbergBlock)


@dataclass(frozen=True, slots=True)
class GutenbergIssue:
    """Structured serialization or HTML validation issue."""

    code: str
    message: str
    block_index: int | None = None


@dataclass(frozen=True, slots=True)
class ResolvedMediaAsset:
    """Verified WordPress media reference resolved from `wordpress_media_mappings`."""

    media_asset_id: str
    wp_media_id: str
    wp_source_url: str
    default_alt: str = ""
    default_caption: str = ""


@dataclass(slots=True)
class GutenbergSerializationResult:
    """Result of serializing raw block dicts with safe fallback and HTML validation."""

    serialized_html: str
    block_count: int
    word_count: int
    errors: list[GutenbergIssue] = field(default_factory=list)
    warnings: list[GutenbergIssue] = field(default_factory=list)


def validate_image_src(
    src: str,
    *,
    site_domain: str = "",
    icpe_env: str = "development",
) -> str:
    """Validate an image URL against SSRF and unsafe-scheme rules (no data: or relative paths)."""
    cleaned = src.strip()
    if not cleaned:
        raise ValueError("Image src must not be empty.")

    lowered = cleaned.lower()
    if lowered.startswith(("data:", "javascript:", "vbscript:", "file:")):
        raise ValueError(f"Unsafe image URL scheme is forbidden: {cleaned[:40]}")

    if any(ch in cleaned for ch in ('"', "'", "<", ">", "\n", "\r")):
        raise ValueError("Image URL contains unsafe HTML characters.")

    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("Image src must be an absolute http(s) URL.")

    normalized_host = parsed.hostname.strip().lower().removeprefix("www.")
    normalized_site = site_domain.strip().lower().removeprefix("www.")
    if normalized_site and normalized_host == normalized_site:
        if icpe_env == "production" and parsed.scheme.lower() != "https":
            raise ValueError("HTTPS is required for image URLs in production.")
        return cleaned

    try:
        validate_outbound_url(cleaned, icpe_env=icpe_env)
    except SSRFError as exc:
        raise ValueError(f"Image src failed SSRF URL validation: {exc}") from exc

    return cleaned


class _TagBalanceParser(HTMLParser):
    """Strict HTML tag-balance and dangerous-attribute checker."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in _FORBIDDEN_HTML_TAGS:
            self.errors.append(f"Forbidden HTML tag <{tag_lower}> detected.")
        for attr_name, attr_val in attrs:
            name_lower = attr_name.lower()
            if name_lower.startswith("on"):
                self.errors.append(f"Inline event handler attribute '{name_lower}' is forbidden.")
            if attr_val is not None and name_lower in ("href", "src", "action"):
                val_lower = attr_val.strip().lower()
                if val_lower.startswith(("javascript:", "vbscript:", "data:")):
                    self.errors.append(
                        f"Unsafe URI scheme in '{name_lower}' attribute is forbidden."
                    )
        if tag_lower not in _VOID_HTML_TAGS:
            self.stack.append(tag_lower)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        tag_lower = tag.lower()
        if tag_lower not in _VOID_HTML_TAGS and self.stack and self.stack[-1] == tag_lower:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower in _VOID_HTML_TAGS:
            return
        if not self.stack:
            self.errors.append(f"Unexpected closing tag </{tag_lower}>.")
            return
        if self.stack[-1] != tag_lower:
            self.errors.append(
                f"Mismatched closing tag </{tag_lower}> (expected </{self.stack[-1]}>)."
            )
            return
        self.stack.pop()


def validate_gutenberg_html(serialized: str) -> list[str]:
    """Validate HTML tag balance, Gutenberg block comments, and XSS safety."""
    if not serialized.strip():
        return []

    parser = _TagBalanceParser()
    parser.feed(serialized)
    parser.close()
    errors = list(parser.errors)

    if parser.stack:
        errors.append(f"Unclosed HTML tags remaining: {', '.join(parser.stack)}.")

    wp_stack: list[str] = []
    for match in _WP_COMMENT_RE.finditer(serialized):
        is_closing = match.group(1) == "/"
        block_name = match.group(2)
        is_self_closing = match.group(3) == "/"
        if is_self_closing and not is_closing:
            continue
        if not is_closing:
            wp_stack.append(block_name)
        else:
            if not wp_stack:
                errors.append(f"Unexpected closing Gutenberg comment <!-- /wp:{block_name} -->.")
            elif wp_stack[-1] != block_name:
                errors.append(
                    f"Mismatched Gutenberg block comment <!-- /wp:{block_name} --> "
                    f"(expected <!-- /wp:{wp_stack[-1]} -->)."
                )
            else:
                wp_stack.pop()

    if wp_stack:
        errors.append(f"Unclosed Gutenberg block comments remaining: {', '.join(wp_stack)}.")

    return errors


def _serialize_single_block(
    block: GutenbergBlock,
    *,
    site_domain: str = "",
    icpe_env: str = "development",
    resolved_media: Mapping[str, ResolvedMediaAsset] | None = None,
    require_resolved_media: bool = False,
) -> str:
    if isinstance(block, HeadingBlock):
        attrs = json.dumps({"level": block.level}, separators=(",", ":"))
        tag = f"h{block.level}"
        return (
            f"<!-- wp:heading {attrs} -->\n"
            f'<{tag} class="wp-block-heading">{html.escape(block.content)}</{tag}>\n'
            f"<!-- /wp:heading -->"
        )
    if isinstance(block, ParagraphBlock):
        escaped = html.escape(block.content)
        return f"<!-- wp:paragraph -->\n<p>{escaped}</p>\n<!-- /wp:paragraph -->"
    if isinstance(block, ListBlock):
        attrs = ' {"ordered":true}' if block.ordered else ""
        tag = "ol" if block.ordered else "ul"
        lis = "".join(f"<li>{html.escape(item)}</li>" for item in block.items)
        return f"<!-- wp:list{attrs} -->\n<{tag}>{lis}</{tag}>\n<!-- /wp:list -->"
    if isinstance(block, QuoteBlock):
        cite = f"<cite>{html.escape(block.citation)}</cite>" if block.citation.strip() else ""
        escaped = html.escape(block.content)
        return (
            "<!-- wp:quote -->\n"
            f'<blockquote class="wp-block-quote"><p>{escaped}</p>{cite}</blockquote>\n'
            "<!-- /wp:quote -->"
        )
    if isinstance(block, CodeBlock):
        attrs = (
            f" {json.dumps({'language': block.language}, separators=(',', ':'))}"
            if block.language.strip()
            else ""
        )
        return (
            f"<!-- wp:code{attrs} -->\n"
            f'<pre class="wp-block-code"><code>{html.escape(block.content)}</code></pre>\n'
            "<!-- /wp:code -->"
        )
    if isinstance(block, SeparatorBlock):
        return (
            "<!-- wp:separator -->\n"
            '<hr class="wp-block-separator has-alpha-channel-opacity"/>\n'
            "<!-- /wp:separator -->"
        )
    if isinstance(block, ImageBlock):
        if block.media_asset_id and block.media_asset_id.strip():
            asset_id = block.media_asset_id.strip()
            resolved = resolved_media.get(asset_id) if resolved_media is not None else None
            if resolved is not None:
                safe_src = validate_image_src(
                    resolved.wp_source_url, site_domain=site_domain, icpe_env=icpe_env
                )
                escaped_src = html.escape(safe_src, quote=True)
                alt_val = block.alt if block.alt.strip() else resolved.default_alt
                cap_val = block.caption if block.caption.strip() else resolved.default_caption
                escaped_alt = html.escape(alt_val, quote=True)
                caption_html = (
                    f'<figcaption class="wp-element-caption">{html.escape(cap_val)}</figcaption>'
                    if cap_val.strip()
                    else ""
                )
                wp_id_clean = resolved.wp_media_id.strip()
                attrs_dict: dict[str, Any] = {"sizeSlug": "large", "linkDestination": "none"}
                if wp_id_clean.isdigit():
                    attrs_dict = {"id": int(wp_id_clean), **attrs_dict}
                attrs_json = json.dumps(attrs_dict, separators=(",", ":"))
                class_attr = (
                    f' class="wp-image-{html.escape(wp_id_clean, quote=True)}"'
                    if wp_id_clean
                    else ""
                )
                return (
                    f"<!-- wp:image {attrs_json} -->\n"
                    f'<figure class="wp-block-image size-large">'
                    f'<img src="{escaped_src}" alt="{escaped_alt}"{class_attr}/>'
                    f"{caption_html}</figure>\n"
                    "<!-- /wp:image -->"
                )
            if require_resolved_media:
                raise ValueError(f"Media asset '{asset_id}' is not synced to WordPress.")

        escaped_alt = html.escape(block.alt, quote=True)
        caption_html = (
            f'<figcaption class="wp-element-caption">{html.escape(block.caption)}</figcaption>'
            if block.caption.strip()
            else ""
        )
        if not block.src.strip() and block.media_asset_id:
            escaped_id = html.escape(block.media_asset_id.strip(), quote=True)
            return (
                "<!-- wp:image -->\n"
                f'<figure class="wp-block-image" data-media-asset-id="{escaped_id}">'
                f"{caption_html}</figure>\n"
                "<!-- /wp:image -->"
            )
        safe_src = validate_image_src(block.src, site_domain=site_domain, icpe_env=icpe_env)
        escaped_src = html.escape(safe_src, quote=True)
        return (
            "<!-- wp:image -->\n"
            f'<figure class="wp-block-image"><img src="{escaped_src}" alt="{escaped_alt}"/>'
            f"{caption_html}</figure>\n"
            "<!-- /wp:image -->"
        )
    if isinstance(block, TableBlock):
        thead = ""
        if block.headers:
            ths = "".join(f"<th>{html.escape(h)}</th>" for h in block.headers)
            thead = f"<thead><tr>{ths}</tr></thead>"
        trs = "".join(
            f"<tr>{''.join(f'<td>{html.escape(cell)}</td>' for cell in row)}</tr>"
            for row in block.rows
        )
        tbody = f"<tbody>{trs}</tbody>"
        caption_html = (
            f'<figcaption class="wp-element-caption">{html.escape(block.caption)}</figcaption>'
            if block.caption.strip()
            else ""
        )
        return (
            "<!-- wp:table -->\n"
            f'<figure class="wp-block-table"><table class="has-fixed-layout">'
            f"{thead}{tbody}</table>{caption_html}</figure>\n"
            "<!-- /wp:table -->"
        )
    if isinstance(block, FaqBlock):
        title_html = (
            f'<h2 class="wp-block-heading">{html.escape(block.title)}</h2>'
            if block.title.strip()
            else ""
        )
        items_html = "".join(
            f'<div class="icpe-faq-item"><h3>{html.escape(item.question)}</h3>'
            f"<p>{html.escape(item.answer)}</p></div>"
            for item in block.items
        )
        return (
            '<!-- wp:group {"className":"icpe-faq"} -->\n'
            f'<div class="wp-block-group icpe-faq">{title_html}{items_html}</div>\n'
            "<!-- /wp:group -->"
        )
    raise ValueError(f"Unsupported block type: {type(block).__name__}")


def serialize_gutenberg_blocks(
    blocks: list[GutenbergBlock],
    *,
    site_domain: str = "",
    icpe_env: str = "development",
    resolved_media: Mapping[str, ResolvedMediaAsset] | None = None,
    require_resolved_media: bool = False,
) -> str:
    """Serialize canonical Gutenberg blocks deterministically with HTML-escaped content."""
    parts = [
        _serialize_single_block(
            block,
            site_domain=site_domain,
            icpe_env=icpe_env,
            resolved_media=resolved_media,
            require_resolved_media=require_resolved_media,
        )
        for block in blocks
    ]
    return "\n\n".join(parts)


def serialize_raw_gutenberg_blocks(
    raw_blocks: list[Any],
    *,
    site_domain: str = "",
    icpe_env: str = "development",
    resolved_media: Mapping[str, ResolvedMediaAsset] | None = None,
    require_resolved_media: bool = False,
) -> GutenbergSerializationResult:
    """Serialize raw block dicts with safe fallback, image URL checks, and HTML validation."""
    parts: list[str] = []
    valid_blocks: list[GutenbergBlock] = []
    errors: list[GutenbergIssue] = []
    warnings: list[GutenbergIssue] = []

    known_types = {
        "core/heading",
        "core/paragraph",
        "core/list",
        "core/quote",
        "core/code",
        "core/separator",
        "core/image",
        "core/table",
        "core/faq",
    }

    for idx, raw in enumerate(raw_blocks):
        if not isinstance(raw, dict):
            errors.append(
                GutenbergIssue(
                    code="invalid_block_structure",
                    message=f"Block {idx} must be a JSON object.",
                    block_index=idx,
                )
            )
            continue

        block_type = str(raw.get("type") or "").strip()
        if not block_type:
            errors.append(
                GutenbergIssue(
                    code="invalid_block_structure",
                    message=f"Block {idx} is missing a 'type' field.",
                    block_index=idx,
                )
            )
            continue

        if block_type not in known_types:
            fallback_text = str(raw.get("content") or raw.get("text") or "").strip()
            if fallback_text:
                escaped = html.escape(fallback_text)
                parts.append(f"<!-- wp:paragraph -->\n<p>{escaped}</p>\n<!-- /wp:paragraph -->")
                warnings.append(
                    GutenbergIssue(
                        code="unsupported_block_fallback",
                        message=(
                            f"Unsupported block type '{block_type}' serialized as safe paragraph."
                        ),
                        block_index=idx,
                    )
                )
            else:
                warnings.append(
                    GutenbergIssue(
                        code="unsupported_block_skipped",
                        message=(
                            f"Unsupported block type '{block_type}' had no text and was skipped."
                        ),
                        block_index=idx,
                    )
                )
            continue

        try:
            block = _BLOCK_ADAPTER.validate_python(raw)
        except ValidationError as exc:
            errors.append(
                GutenbergIssue(
                    code="invalid_block_structure",
                    message=(
                        f"Block {idx} ({block_type}) failed validation: "
                        f"{exc.error_count()} error(s)."
                    ),
                    block_index=idx,
                )
            )
            continue

        try:
            serialized_block = _serialize_single_block(
                block,
                site_domain=site_domain,
                icpe_env=icpe_env,
                resolved_media=resolved_media,
                require_resolved_media=require_resolved_media,
            )
        except ValueError as exc:
            if isinstance(block, ImageBlock):
                code = (
                    "media_not_synced_to_wordpress"
                    if "not synced to WordPress" in str(exc)
                    else "invalid_image_src"
                )
            else:
                code = "invalid_block_structure"
            errors.append(
                GutenbergIssue(
                    code=code,
                    message=f"Block {idx} ({block_type}): {exc}",
                    block_index=idx,
                )
            )
            continue

        valid_blocks.append(block)
        parts.append(serialized_block)

    serialized_html = "\n\n".join(parts)
    for html_err in validate_gutenberg_html(serialized_html):
        errors.append(
            GutenbergIssue(
                code="invalid_gutenberg_html",
                message=html_err,
            )
        )

    return GutenbergSerializationResult(
        serialized_html=serialized_html,
        block_count=len(parts),
        word_count=compute_word_count(valid_blocks),
        errors=errors,
        warnings=warnings,
    )


def normalize_gutenberg_content(raw_html: str) -> str:
    """Normalize line endings and surrounding blank lines for deterministic read-back comparison.

    WordPress `context=edit` may normalize CRLF to LF or trim surrounding whitespace; this
    function normalizes line endings, strips per-line leading/trailing whitespace, and collapses
    empty lines while preserving all Gutenberg block comments, HTML tags, attributes, and text.
    """
    normalized_lines = [
        line.strip() for line in raw_html.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    return "\n".join(line for line in normalized_lines if line)


def compute_word_count(blocks: list[GutenbergBlock]) -> int:
    """Compute deterministic word count across textual Gutenberg blocks."""
    total = 0
    for block in blocks:
        if isinstance(block, (HeadingBlock, ParagraphBlock)):
            total += len(block.content.split())
        elif isinstance(block, ListBlock):
            total += sum(len(item.split()) for item in block.items)
        elif isinstance(block, QuoteBlock):
            total += len(block.content.split()) + len(block.citation.split())
        elif isinstance(block, TableBlock):
            total += sum(len(h.split()) for h in block.headers)
            total += sum(len(cell.split()) for row in block.rows for cell in row)
            total += len(block.caption.split())
        elif isinstance(block, FaqBlock):
            total += len(block.title.split())
            total += sum(
                len(item.question.split()) + len(item.answer.split()) for item in block.items
            )
    return total
