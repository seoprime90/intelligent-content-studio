"""Deterministic Gutenberg block serialization and word-count helpers."""

from __future__ import annotations

import html
import json

from icpe.schemas.articles import (
    CodeBlock,
    GutenbergBlock,
    HeadingBlock,
    ListBlock,
    ParagraphBlock,
    QuoteBlock,
    SeparatorBlock,
)


def serialize_gutenberg_blocks(blocks: list[GutenbergBlock]) -> str:
    """Serialize canonical Gutenberg blocks deterministically with HTML-escaped content."""
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, HeadingBlock):
            attrs = json.dumps({"level": block.level}, separators=(",", ":"))
            tag = f"h{block.level}"
            parts.append(
                f"<!-- wp:heading {attrs} -->\n"
                f'<{tag} class="wp-block-heading">{html.escape(block.content)}</{tag}>\n'
                f"<!-- /wp:heading -->"
            )
        elif isinstance(block, ParagraphBlock):
            escaped = html.escape(block.content)
            parts.append(f"<!-- wp:paragraph -->\n<p>{escaped}</p>\n<!-- /wp:paragraph -->")
        elif isinstance(block, ListBlock):
            attrs = ' {"ordered":true}' if block.ordered else ""
            tag = "ol" if block.ordered else "ul"
            lis = "".join(f"<li>{html.escape(item)}</li>" for item in block.items)
            parts.append(f"<!-- wp:list{attrs} -->\n<{tag}>{lis}</{tag}>\n<!-- /wp:list -->")
        elif isinstance(block, QuoteBlock):
            cite = f"<cite>{html.escape(block.citation)}</cite>" if block.citation.strip() else ""
            escaped = html.escape(block.content)
            parts.append(
                "<!-- wp:quote -->\n"
                f'<blockquote class="wp-block-quote"><p>{escaped}</p>{cite}</blockquote>\n'
                "<!-- /wp:quote -->"
            )
        elif isinstance(block, CodeBlock):
            attrs = (
                f" {json.dumps({'language': block.language}, separators=(',', ':'))}"
                if block.language.strip()
                else ""
            )
            parts.append(
                f"<!-- wp:code{attrs} -->\n"
                f'<pre class="wp-block-code"><code>{html.escape(block.content)}</code></pre>\n'
                "<!-- /wp:code -->"
            )
        elif isinstance(block, SeparatorBlock):
            parts.append(
                "<!-- wp:separator -->\n"
                '<hr class="wp-block-separator has-alpha-channel-opacity"/>\n'
                "<!-- /wp:separator -->"
            )
    return "\n\n".join(parts)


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
    return total
