---
name: wordpress-integration
description: >-
  Guides read-only WordPress REST API v2, Rank Math metadata extraction, and
  WordPress test-site verification for ICPE. Use when modifying WordPress
  adapters, Rank Math parsing, sync pipelines, or testing WordPress sites.
---

# WordPress Integration

## Scope & Responsibilities
- Covers `backend/src/icpe/integrations/wordpress.py` (`WordPressRestAdapter`, `parse_rankmath_head_html`), `SyncService` WordPress discovery, and safe WordPress MCP / Playwright test-site checks.

## When to Use
- Updating WP post/page discovery, pagination, or Rank Math metadata extraction.
- Testing connectivity against a designated WordPress test site or debugging `rank_math_focus_keyword` visibility.

## Engineering Standards
- Discovery and sync in `WordPressRestAdapter` are **strictly read-only** (`GET` requests to `/wp-json/wp/v2/users/me`, `posts`, `pages`, and `/wp-json/rankmath/v1/getHead`).
- Respect Rank Math fallback priority documented in `docs/adr/ADR-003-rankmath-metadata.md`:
  1. Exposed REST `meta` fields (`rank_math_focus_keyword`, `rank_math_title`, `rank_math_description`, etc., via optional read-only MU-plugin).
  2. `/wp-json/rankmath/v1/getHead` HTML parsing fallback (`parse_rankmath_head_html`).
- Normalize URL paths cleanly (`normalize_url_path`) so WordPress pages correlate accurately with Google Search Console page URLs.

## Implementation Procedures
1. Configure test WordPress credentials in ICPE `/keywords/sites` or local `.env` (`WP_TEST_SITE_URL`, `WP_TEST_USERNAME`, `WP_TEST_APP_PASSWORD`) using a dedicated Application Password.
2. Verify connectivity via `POST /api/v1/sites/{site_id}/integrations/wordpress` (backend validates via `/wp-json/wp/v2/users/me` and encrypts credentials with `CredentialVault`).
3. Run incremental/full sync (`POST /api/v1/sites/{site_id}/sync`) and confirm idempotency in `content_pages` and `sync_history`.

## Testing Requirements
- Unit & adapter tests with mocked HTTP responses: `cd backend && uv run pytest tests/test_wordpress_adapter.py tests/test_sync_dedup.py`.
- Playwright UI checks against test WordPress sites must use test accounts only.

## Security Constraints
- **Never** publish, edit, or delete WordPress posts/pages/settings via MCP or scripts without explicit user authorization.
- Never commit WordPress Application Passwords or test URLs with credentials; store encrypted at rest in `site_integrations.encrypted_credentials`.

## References
- [backend/src/icpe/integrations/wordpress.py](../../../backend/src/icpe/integrations/wordpress.py)
- [docs/integrations/wordpress-rankmath-gsc.md](../../../docs/integrations/wordpress-rankmath-gsc.md)
- [docs/adr/ADR-003-rankmath-metadata.md](../../../docs/adr/ADR-003-rankmath-metadata.md)
