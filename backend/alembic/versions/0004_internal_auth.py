"""Add internal authentication tables, FOR ALL RLS, and role privilege separation.

Revision ID: 0004_internal_auth
Revises: 0003_rls_and_mcp
Create Date: 2026-12-01 14:45:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_internal_auth"
down_revision = "0003_rls_and_mcp"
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

NON_CREDENTIAL_TENANT_TABLES = tuple(
    tbl for tbl in TENANT_TABLES if tbl not in {"site_integrations", "ai_providers"}
)

AUTH_TABLES = (
    "users",
    "tenant_memberships",
    "refresh_tokens",
    "tenant_invitations",
    "auth_security_events",
    "external_identities",
)


def upgrade() -> None:
    # Step 1: Detect existing roles and conditionally create missing NOLOGIN roles before any
    # role-scoped RLS policies or grants reference them.
    op.execute(
        """
        DO $$
        DECLARE
            can_create boolean;
            role_name text;
        BEGIN
            SELECT (rolsuper OR rolcreaterole) INTO can_create
            FROM pg_roles
            WHERE rolname = current_user;

            FOREACH role_name IN ARRAY ARRAY[
                'icpe_app_runtime',
                'icpe_auth_lookup',
                'icpe_mcp_readonly'
            ]
            LOOP
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
                    IF can_create THEN
                        EXECUTE format(
                            'CREATE ROLE %I NOLOGIN NOSUPERUSER '
                            || 'NOCREATEDB NOCREATEROLE NOBYPASSRLS',
                            role_name
                        );
                    ELSIF role_name IN ('icpe_app_runtime', 'icpe_auth_lookup') THEN
                        RAISE EXCEPTION
                            '"""
        "Required database role % does not exist and current_user % "
        "lacks CREATEROLE; pre-create icpe_app_runtime and "
        "icpe_auth_lookup before running migration 0004_internal_auth"
        """',
                            role_name,
                            current_user;
                    END IF;
                END IF;
            END LOOP;
        END $$;
        """
    )

    # Step 2: Create internal identity, session, invitation, audit, and external identity tables.
    op.create_table(
        "users",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("is_platform_admin", sa.Boolean(), nullable=False),
        sa.Column("must_change_password", sa.Boolean(), nullable=False),
        sa.Column("token_version", sa.Integer(), nullable=False),
        sa.Column("failed_login_attempts", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("status IN ('active', 'disabled', 'suspended')", name="ck_users_status"),
        sa.CheckConstraint("token_version >= 1", name="ck_users_token_version_pos"),
        sa.CheckConstraint("failed_login_attempts >= 0", name="ck_users_failed_attempts_nonneg"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_users_status", "users", ["status"], unique=False)
    op.create_index("uq_users_email_lower", "users", [sa.text("lower(email)")], unique=True)

    op.create_table(
        "tenant_memberships",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("invited_by", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'admin', 'editor', 'viewer')",
            name="ck_tenant_memberships_role",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'invited', 'suspended')",
            name="ck_tenant_memberships_status",
        ),
        sa.ForeignKeyConstraint(["invited_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "tenant_id", name="uq_tenant_memberships_user_tenant"),
    )
    op.create_index(
        op.f("ix_tenant_memberships_tenant_id"), "tenant_memberships", ["tenant_id"], unique=False
    )
    op.create_index(
        "ix_tenant_memberships_tenant_status_role",
        "tenant_memberships",
        ["tenant_id", "status", "role"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tenant_memberships_user_id"), "tenant_memberships", ["user_id"], unique=False
    )
    op.create_index(
        "ix_tenant_memberships_user_status",
        "tenant_memberships",
        ["user_id", "status"],
        unique=False,
    )

    op.create_table(
        "refresh_tokens",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("family_id", sa.String(length=64), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("parent_token_id", sa.String(length=64), nullable=True),
        sa.Column("replaced_by_token_id", sa.String(length=64), nullable=True),
        sa.Column("family_created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoke_reason", sa.String(length=32), nullable=True),
        sa.Column("grace_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ip_prefix", sa.String(length=64), nullable=True),
        sa.Column("user_agent_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "revoke_reason IS NULL OR revoke_reason IN "
            "('rotated', 'logout', 'logout_all', 'password_reset', "
            "'reuse_detected', 'membership_revoked')",
            name="ck_refresh_tokens_revoke_reason",
        ),
        sa.ForeignKeyConstraint(["parent_token_id"], ["refresh_tokens.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["user_id", "tenant_id"],
            ["tenant_memberships.user_id", "tenant_memberships.tenant_id"],
            ondelete="CASCADE",
            name="fk_refresh_tokens_membership",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_refresh_tokens_token_hash"),
    )
    op.create_index("ix_refresh_tokens_expires_at", "refresh_tokens", ["expires_at"], unique=False)
    op.create_index(
        op.f("ix_refresh_tokens_family_id"), "refresh_tokens", ["family_id"], unique=False
    )
    op.create_index(
        "ix_refresh_tokens_family_revoked",
        "refresh_tokens",
        ["family_id", "revoked_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_refresh_tokens_tenant_id"), "refresh_tokens", ["tenant_id"], unique=False
    )
    op.create_index(op.f("ix_refresh_tokens_user_id"), "refresh_tokens", ["user_id"], unique=False)
    op.create_index(
        "ix_refresh_tokens_user_revoked", "refresh_tokens", ["user_id", "revoked_at"], unique=False
    )

    op.create_table(
        "tenant_invitations",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=True),
        sa.Column("invited_by", sa.String(length=64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'admin', 'editor', 'viewer')",
            name="ck_tenant_invitations_role",
        ),
        sa.CheckConstraint(
            "user_id IS NOT NULL OR token_hash IS NOT NULL",
            name="ck_tenant_invitations_target_or_token",
        ),
        sa.ForeignKeyConstraint(["invited_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_tenant_invitations_tenant_id"), "tenant_invitations", ["tenant_id"], unique=False
    )
    op.create_index(
        op.f("ix_tenant_invitations_user_id"), "tenant_invitations", ["user_id"], unique=False
    )
    op.create_index(
        "uq_tenant_invitations_open_email",
        "tenant_invitations",
        ["tenant_id", sa.text("lower(email)")],
        unique=True,
        sqlite_where=sa.text("accepted_at IS NULL"),
        postgresql_where=sa.text("accepted_at IS NULL"),
    )
    op.create_index(
        "uq_tenant_invitations_token_hash",
        "tenant_invitations",
        ["token_hash"],
        unique=True,
        sqlite_where=sa.text("token_hash IS NOT NULL"),
        postgresql_where=sa.text("token_hash IS NOT NULL"),
    )

    op.create_table(
        "auth_security_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=128), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=True),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("email_hash", sa.String(length=64), nullable=True),
        sa.Column("ip_prefix", sa.String(length=64), nullable=True),
        sa.Column(
            "details_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_auth_sec_events_email_created",
        "auth_security_events",
        ["email_hash", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_auth_sec_events_tenant_created",
        "auth_security_events",
        ["tenant_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_auth_sec_events_type_created",
        "auth_security_events",
        ["event_type", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_auth_sec_events_user_created",
        "auth_security_events",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "external_identities",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("external_subject", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider", "external_subject", name="uq_external_identities_provider_subject"
        ),
        sa.UniqueConstraint("user_id", "provider", name="uq_external_identities_user_provider"),
    )
    op.create_index(
        op.f("ix_external_identities_user_id"), "external_identities", ["user_id"], unique=False
    )

    # Database-level append-only enforcement on auth_security_events
    op.execute(
        """
        CREATE OR REPLACE FUNCTION icpe_prevent_auth_security_events_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'auth_security_events is append-only; % is not permitted', TG_OP
                USING ERRCODE = '42501';
        END;
        $$;

        CREATE TRIGGER trg_auth_security_events_append_only
        BEFORE UPDATE OR DELETE ON auth_security_events
        FOR EACH ROW
        EXECUTE FUNCTION icpe_prevent_auth_security_events_mutation();

        CREATE TRIGGER trg_auth_security_events_no_truncate
        BEFORE TRUNCATE ON auth_security_events
        FOR EACH STATEMENT
        EXECUTE FUNCTION icpe_prevent_auth_security_events_mutation();
        """
    )

    # Step 3: Role-scoped RLS policies on tenants and FOR ALL RLS policies on domain TENANT_TABLES.
    op.execute("DROP POLICY IF EXISTS tenants_isolation ON tenants;")
    op.execute(
        """
        CREATE POLICY tenants_app_runtime_select ON tenants
        FOR SELECT
        TO icpe_app_runtime
        USING (id = NULLIF(current_setting('app.current_tenant_id', true), ''));

        CREATE POLICY tenants_auth_lookup_select ON tenants
        FOR SELECT
        TO icpe_auth_lookup
        USING (
            id = NULLIF(current_setting('app.current_tenant_id', true), '')
            OR EXISTS (
                SELECT 1
                FROM tenant_memberships tm
                WHERE tm.tenant_id = tenants.id
                  AND tm.user_id = NULLIF(current_setting('app.current_user_id', true), '')
            )
        );

        CREATE POLICY tenants_auth_lookup_insert ON tenants
        FOR INSERT
        TO icpe_auth_lookup
        WITH CHECK (id = NULLIF(current_setting('app.current_tenant_id', true), ''));

        CREATE POLICY tenants_auth_lookup_update ON tenants
        FOR UPDATE
        TO icpe_auth_lookup
        USING (id = NULLIF(current_setting('app.current_tenant_id', true), ''))
        WITH CHECK (id = NULLIF(current_setting('app.current_tenant_id', true), ''));

        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                CREATE POLICY tenants_mcp_readonly_select ON tenants
                FOR SELECT
                TO icpe_mcp_readonly
                USING (id = NULLIF(current_setting('app.current_tenant_id', true), ''));
            END IF;
        END $$;
        """
    )

    for tbl in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
        op.execute(
            f"""
            CREATE POLICY {tbl}_tenant_isolation ON {tbl}
            FOR ALL
            USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))
            WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));
            """
        )

    # Step 4: Scoped schema and table grants/revokes (intentionally persistent PUBLIC schema
    # hardening; no wildcard REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC).
    auth_table_list = ", ".join(AUTH_TABLES)
    all_tenant_table_list = ", ".join(TENANT_TABLES)
    non_cred_tenant_table_list = ", ".join(NON_CREDENTIAL_TENANT_TABLES)
    auth_rw_table_list = ", ".join(tbl for tbl in AUTH_TABLES if tbl != "auth_security_events")

    op.execute(
        f"""
        REVOKE CREATE ON SCHEMA public FROM PUBLIC;
        REVOKE CREATE ON SCHEMA public FROM icpe_app_runtime, icpe_auth_lookup;
        GRANT USAGE ON SCHEMA public TO icpe_app_runtime, icpe_auth_lookup;

        REVOKE ALL ON {auth_table_list} FROM PUBLIC, icpe_app_runtime;
        REVOKE ALL ON tenants, ai_capabilities, {all_tenant_table_list}
            FROM icpe_app_runtime, icpe_auth_lookup;

        GRANT SELECT ON tenants, ai_capabilities TO icpe_app_runtime;
        GRANT SELECT, INSERT, UPDATE, DELETE ON {all_tenant_table_list} TO icpe_app_runtime;

        GRANT SELECT, INSERT, UPDATE ON tenants TO icpe_auth_lookup;
        GRANT SELECT, INSERT, UPDATE, DELETE ON {auth_rw_table_list} TO icpe_auth_lookup;
        GRANT SELECT, INSERT ON auth_security_events TO icpe_auth_lookup;

        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                REVOKE CREATE ON SCHEMA public FROM icpe_mcp_readonly;
                GRANT USAGE ON SCHEMA public TO icpe_mcp_readonly;
                REVOKE ALL ON {auth_table_list} FROM icpe_mcp_readonly;
                REVOKE SELECT, INSERT, UPDATE, DELETE, TRUNCATE
                    ON tenants, ai_capabilities, {all_tenant_table_list}
                    FROM icpe_mcp_readonly;
                GRANT SELECT ON tenants, ai_capabilities, {non_cred_tenant_table_list}
                    TO icpe_mcp_readonly;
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
    auth_table_list = ", ".join(AUTH_TABLES)
    all_tenant_table_list = ", ".join(TENANT_TABLES)

    # Restore 0003 privilege state on existing tables (cluster-global roles and PUBLIC CREATE
    # hardening are intentionally persistent across downgrade).
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                REVOKE ALL ON tenants, ai_capabilities, {all_tenant_table_list}
                    FROM icpe_app_runtime;
                REVOKE ALL ON {auth_table_list} FROM icpe_app_runtime;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_auth_lookup') THEN
                REVOKE ALL ON tenants, ai_capabilities, {all_tenant_table_list}
                    FROM icpe_auth_lookup;
                REVOKE ALL ON {auth_table_list} FROM icpe_auth_lookup;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                REVOKE ALL ON {auth_table_list} FROM icpe_mcp_readonly;
                REVOKE ALL ON tenants, ai_capabilities, {all_tenant_table_list}
                    FROM icpe_mcp_readonly;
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

    # Restore 0003 FOR SELECT RLS policies
    for tbl in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
        op.execute(
            f"""
            CREATE POLICY {tbl}_tenant_isolation ON {tbl}
            FOR SELECT
            USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));
            """
        )

    op.execute("DROP POLICY IF EXISTS tenants_mcp_readonly_select ON tenants;")
    op.execute("DROP POLICY IF EXISTS tenants_auth_lookup_update ON tenants;")
    op.execute("DROP POLICY IF EXISTS tenants_auth_lookup_insert ON tenants;")
    op.execute("DROP POLICY IF EXISTS tenants_auth_lookup_select ON tenants;")
    op.execute("DROP POLICY IF EXISTS tenants_app_runtime_select ON tenants;")
    op.execute(
        """
        CREATE POLICY tenants_isolation ON tenants
        FOR SELECT
        USING (id = NULLIF(current_setting('app.current_tenant_id', true), ''));
        """
    )

    # Drop append-only triggers/function and auth tables in reverse dependency order
    op.execute(
        """
        DROP TRIGGER IF EXISTS trg_auth_security_events_no_truncate ON auth_security_events;
        DROP TRIGGER IF EXISTS trg_auth_security_events_append_only ON auth_security_events;
        DROP FUNCTION IF EXISTS icpe_prevent_auth_security_events_mutation();
        """
    )

    op.drop_index(op.f("ix_external_identities_user_id"), table_name="external_identities")
    op.drop_table("external_identities")

    op.drop_index("ix_auth_sec_events_user_created", table_name="auth_security_events")
    op.drop_index("ix_auth_sec_events_type_created", table_name="auth_security_events")
    op.drop_index("ix_auth_sec_events_tenant_created", table_name="auth_security_events")
    op.drop_index("ix_auth_sec_events_email_created", table_name="auth_security_events")
    op.drop_table("auth_security_events")

    op.drop_index(
        "uq_tenant_invitations_token_hash",
        table_name="tenant_invitations",
        sqlite_where=sa.text("token_hash IS NOT NULL"),
        postgresql_where=sa.text("token_hash IS NOT NULL"),
    )
    op.drop_index(
        "uq_tenant_invitations_open_email",
        table_name="tenant_invitations",
        sqlite_where=sa.text("accepted_at IS NULL"),
        postgresql_where=sa.text("accepted_at IS NULL"),
    )
    op.drop_index(op.f("ix_tenant_invitations_user_id"), table_name="tenant_invitations")
    op.drop_index(op.f("ix_tenant_invitations_tenant_id"), table_name="tenant_invitations")
    op.drop_table("tenant_invitations")

    op.drop_index("ix_refresh_tokens_user_revoked", table_name="refresh_tokens")
    op.drop_index(op.f("ix_refresh_tokens_user_id"), table_name="refresh_tokens")
    op.drop_index(op.f("ix_refresh_tokens_tenant_id"), table_name="refresh_tokens")
    op.drop_index("ix_refresh_tokens_family_revoked", table_name="refresh_tokens")
    op.drop_index(op.f("ix_refresh_tokens_family_id"), table_name="refresh_tokens")
    op.drop_index("ix_refresh_tokens_expires_at", table_name="refresh_tokens")
    op.drop_table("refresh_tokens")

    op.drop_index("ix_tenant_memberships_user_status", table_name="tenant_memberships")
    op.drop_index(op.f("ix_tenant_memberships_user_id"), table_name="tenant_memberships")
    op.drop_index("ix_tenant_memberships_tenant_status_role", table_name="tenant_memberships")
    op.drop_index(op.f("ix_tenant_memberships_tenant_id"), table_name="tenant_memberships")
    op.drop_table("tenant_memberships")

    op.drop_index("uq_users_email_lower", table_name="users")
    op.drop_index("ix_users_status", table_name="users")
    op.drop_table("users")
