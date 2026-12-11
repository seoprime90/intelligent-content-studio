# Integration Guide: WordPress, Rank Math, and Google Search Console

## 1. Local Development Startup

1. Start PostgreSQL 17 and Redis:
   ```bash
   docker compose -f docker-compose.dev.yml up -d
   ```
2. Copy environment variables:
   ```bash
   cp .env.example .env
   ```
   Generate a Fernet key for `ICPE_CREDENTIAL_ENCRYPTION_KEY`:
   ```bash
   cd backend && uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
3. Run database migrations and start FastAPI:
   ```bash
   cd backend
   uv sync --dev
   uv run alembic upgrade head
   uv run uvicorn icpe.main:app --reload --port 8000
   ```
4. Start the TanStack Start frontend:
   ```bash
   npm run dev
   ```

## 2. Connecting a Test WordPress Site (Read-Only)

1. In WordPress Admin (`Users -> Profile -> Application Passwords`), create an Application Password for a dedicated read-only/editor user.
2. In ICPE (`/keywords/sites`), click **تنظیم اتصال** -> **WordPress + Rank Math** and enter the site URL, username, and Application Password.
3. ICPE verifies connectivity via `GET /wp-json/wp/v2/users/me` and stores credentials encrypted in PostgreSQL (`site_integrations.encrypted_credentials`). ICPE never modifies WordPress posts or pages during discovery.

### Exposing Rank Math Focus Keywords via WordPress REST API

By default, WordPress protects `rank_math_*` post meta keys from appearing in `/wp-json/wp/v2/posts`. ICPE automatically falls back to `/wp-json/rankmath/v1/getHead` for SEO title, meta description, and canonical URL, and additionally reads `rank_math_focus_keyword` if exposed via a lightweight read-only snippet in a custom MU-plugin (`wp-content/mu-plugins/icpe-rankmath-rest.php`):

```php
<?php
/**
 * Expose read-only Rank Math SEO meta fields in WordPress REST API responses.
 */
add_action('init', function () {
    $keys = [
        'rank_math_focus_keyword',
        'rank_math_title',
        'rank_math_description',
        'rank_math_canonical_url',
        'rank_math_robots',
        'rank_math_seo_score',
    ];
    foreach (['post', 'page'] as $post_type) {
        foreach ($keys as $key) {
            register_post_meta($post_type, $key, [
                'type'          => 'string',
                'single'        => true,
                'show_in_rest'  => true,
                'auth_callback' => function () {
                    return current_user_can('edit_posts');
                },
            ]);
        }
    }
});
```

## 3. Connecting Google Search Console

1. Create a Google Cloud Service Account with the **Search Console API** enabled (read-only).
2. Add the Service Account's `client_email` as a **Restricted** (read-only) user inside Google Search Console for your property (e.g. `sc-domain:example.com` or `https://example.com/`).
3. In ICPE (`/keywords/sites`), open **تنظیم اتصال -> Google Search Console**, enter the Property URI, and paste the Service Account JSON.
4. Trigger **همگام‌سازی سایت** to import historical query/page/date clicks, impressions, CTR, and average position. Search volume remains `null` (`نامشخص`) because GSC does not supply search volume.

## 4. WordPress Media Library Sync & Recovery (`CP-05`)

1. Ensure the WordPress site capability check reports `media_upload_supported: true` (`POST /api/v1/sites/{site_id}/wordpress/discover`).
2. Enqueue asynchronous media upload via `POST /api/v1/sites/{site_id}/media/{asset_id}/wordpress-upload` (`202 Accepted`). `WordPressMediaSyncWorker` downloads the EXIF-stripped `web.webp` variant from MinIO, deduplicates by `(tenant_id, site_id, sha256_uploaded)`, uploads via `SSRFNetworkBackend` (`POST /wp-json/wp/v2/media`), and verifies persistence with `GET /wp-json/wp/v2/media/{id}?context=edit`.
3. If an upload times out, returns an ambiguous 5xx, or fails `context=edit` read-back verification, the mapping transitions to `requires_attention` (never blindly retrying `POST /wp/v2/media`). Resolve via `POST /api/v1/wordpress/media-mappings/{mapping_id}/resolve` using `attach_existing` (with numeric `wp_media_id` verified against the site domain) or `confirm_no_remote_media`.
4. `WpPreflightService` and `WordPressSyncWorker` block draft delivery if any `core/image` `media_asset_id` is not `ready` or not `synced` on the target site.

## 5. WordPress Capability & Gutenberg Detection (`C2.2`)

- `WordPressRestAdapter.discover_capabilities()` queries `/wp-json/wp/v2/types?context=edit` when authenticated (falling back to `/wp-json/wp/v2/types` on `400`/`401`/`403` or unauthenticated calls), because WordPress omits `supports` in default `context=view`.
- Each entry in `post_types` records `editor_supported`: `true` or `false` when `supports` is present, and `null` when `supports` is omitted/unavailable (avoiding conflating unknown edit-context availability with unsupported). Aggregate `gutenberg_supported` reflects `post` (`editor_supported == true`), falling back to `page` only if `post` is absent, so auxiliary types such as `wp_block` do not mask a disabled `post` editor.
