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
