# ADR-003: Rank Math Metadata Retrieval Strategy

- **Status:** Accepted
- **Date:** 2026-11-30
- **Context:** Standard WordPress REST API responses (`/wp-json/wp/v2/posts` and `/pages`) do not expose protected post meta keys such as `rank_math_focus_keyword`, `rank_math_title`, `rank_math_description`, or `rank_math_seo_score` by default unless explicitly registered for REST.
- **Decision:** Implement a resilient, read-only multi-tier extraction strategy in `WordPressRestAdapter`:
  1. **Primary (WP REST `meta`):** Read `rank_math_*` keys when exposed on `/wp-json/wp/v2/{posts|pages}` (e.g. via `context=edit` with Application Password + a lightweight read-only meta registration snippet on WordPress).
  2. **Secondary (Rank Math Headless Endpoint):** Query `GET /wp-json/rankmath/v1/getHead?url=<page_url>` when enabled on the WordPress site to extract rendered SEO `<title>`, `<meta name="description">`, `<link rel="canonical">`, robots directives, and JSON-LD schema.
  3. **Fallback (HTML/WP Native):** Fall back to WordPress post title, excerpt, and link when Rank Math metadata is unavailable, recording `rankmath_source` and coverage flags so missing fields are transparent.
- **Consequences:** Sync works immediately against unmodified WordPress sites while supporting full Rank Math focus-keyword extraction once the documented read-only WordPress meta exposure snippet is active.
