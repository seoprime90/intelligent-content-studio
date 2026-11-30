"""Enable PostgreSQL Row-Level Security and restrict MCP readonly credential columns.

Revision ID: 0003_rls_and_mcp
Revises: 870875bbbf4b
Create Date: 2026-11-30 15:40:00
"""

from __future__ import annotations

from alembic import op

revision = "0003_rls_and_mcp"
down_revision = "870875bbbf4b"
branch_labels = None
depends_on = None

TENANT_TABLES = (
    "sites",
    "site_integrations",
    "content_pages",
    "keyword_sources",
    "keywords",
    "page_keywords",
    "keyword_metrics",
    "search_intents",
    "topic_clusters",
    "cluster_versions",
    "serp_snapshots",
    "sync_jobs",
    "sync_history",
    "analysis_results",
    "recommendations",
    "domain_events",
    "ai_providers",
    "provider_capabilities",
    "ai_models",
    "ai_task_profiles",
    "ai_routing_rules",
    "ai_fallback_rules",
    "ai_usage_records",
    "ai_request_logs",
    "ai_evaluation_records",
)


def upgrade() -> None:
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY tenants_isolation ON tenants
        FOR SELECT
        USING (id = NULLIF(current_setting('app.current_tenant_id', true), ''));
        """
    )

    for tbl in TENANT_TABLES:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY {tbl}_tenant_isolation ON {tbl}
            FOR SELECT
            USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));
            """
        )

    # Harden icpe_mcp_readonly when present: deny credential columns and write privileges
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                REVOKE CREATE ON SCHEMA public FROM PUBLIC, icpe_mcp_readonly;
                REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public FROM icpe_mcp_readonly;
                REVOKE SELECT ON site_integrations, ai_providers FROM icpe_mcp_readonly;
                GRANT SELECT (
                    id, tenant_id, site_id, provider, status, config_json,
                    last_checked_at, last_error, created_at, updated_at
                ) ON site_integrations TO icpe_mcp_readonly;
                GRANT SELECT (
                    id, tenant_id, vendor, name, adapter_type, base_url, is_enabled,
                    health_status, failure_count, circuit_open_until, last_checked_at,
                    last_error, config_json, created_at, updated_at
                ) ON ai_providers TO icpe_mcp_readonly;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                GRANT SELECT ON site_integrations, ai_providers TO icpe_mcp_readonly;
            END IF;
        END $$;
        """
    )
    for tbl in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")
    op.execute("DROP POLICY IF EXISTS tenants_isolation ON tenants;")
    op.execute("ALTER TABLE tenants DISABLE ROW LEVEL SECURITY;")
