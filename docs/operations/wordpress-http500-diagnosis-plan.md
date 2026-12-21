# WordPress HTTP 500 Read-Only Diagnostic Plan

## Confirmed Incident Evidence (December 21, 2026)

During the latest `full_sync` job on `https://icpe.pakzhi.com`, the WordPress REST API returned **HTTP 500** for:

```text
GET /wp-json/wp/v2/posts?per_page=100&page=1&_embed=wp:term&status=publish
```

Impact observed in ICPE:
- `items_discovered = 0`, `items_upserted = 0`
- `site.last_sync_at = null`
- Prior to the provider-isolation remediation in `SyncService`, this WordPress HTTP 500 aborted the entire `full_sync` job before Google Search Console (`gsc_performance`) ran.

## Scope & Safety Rules

- This plan is strictly **read-only**.
- Do **not** modify WordPress plugins, themes, PHP settings, hosting configuration, or production content during diagnosis.
- Redact credentials, cookies, tokens, and customer data before sharing logs.

## Read-Only Diagnostic Steps (WordPress / Hosting Side)

1. **Reproduce the exact request safely (read-only) with reduced parameters:**
   - Compare `per_page=100&_embed=wp:term` vs `per_page=10` (without `_embed=wp:term`) to test whether memory exhaustion or a taxonomy/term serialization hook triggers the 500.
   - Check authenticated vs unauthenticated responses (`status=publish` is public if REST API is open).
2. **Inspect PHP and web-server error logs around the exact sync timestamp:**
   - Look for `Fatal error`, `Allowed memory size exhausted`, `Maximum execution time exceeded`, or uncaught exceptions in plugins hooking into `rest_prepare_post`, `rest_post_query`, or taxonomy term filters (e.g., Rank Math, caching, security, or custom theme functions).
3. **Check PHP runtime limits and active versions (read-only):**
   - Inspect `memory_limit`, `max_execution_time`, `upload_max_filesize`, and PHP version/opcache health.
4. **Inspect database / slow query logs (read-only):**
   - Verify whether `_embed=wp:term` with `per_page=100` triggers excessive joins or timeouts on `wp_posts`, `wp_term_relationships`, or `wp_postmeta`.
5. **Check Rank Math / plugin compatibility notes:**
   - Confirm whether REST meta registration or Rank Math SEO hooks throw on specific posts (e.g., posts with malformed meta or missing term relations).

## Decision Criteria After Diagnosis

- If caused by `per_page=100` memory/timeout limits, consider making ICPE's `WordPressRestAdapter` page size configurable (separate follow-up PR) or adjusting server PHP limits under separate hosting authorization.
- If caused by a specific WordPress plugin/theme fatal error, remediate it in a controlled WordPress maintenance window with backup and rollback plan.
