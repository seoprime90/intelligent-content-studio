# Operator Authentication CLI

The `icpe auth` commands support the first tenant owner bootstrap and controlled password recovery. They write through the isolated authentication database pool and record changes in the append-only `auth_security_events` table.

## Least privilege

Set `ICPE_AUTH_DATABASE_URL` in the operator's secret-managed environment to a dedicated login that is **not** a table owner, migrator, superuser, or `BYPASSRLS` role. The production login should inherit the grants of `icpe_auth_lookup` and have `NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`, and `NOBYPASSRLS`. Never run these commands with `icpe_migrator` or a schema-owner credential. Do not put database credentials in command arguments or shell history.

Run commands from `backend/`:

```bash
uv run icpe auth bootstrap-admin --email owner@example.com \
  --tenant-id acme --tenant-name "Acme"
uv run python -m icpe.cli auth bootstrap-admin --email owner@example.com \
  --tenant-id acme --tenant-name "Acme"
```

With no password source option, the CLI prompts twice using masked `getpass` input. Passwords must be 12–128 characters. For automation, pipe a protected secret to `--password-stdin`, or use an owner-readable regular file with mode `0600`:

```bash
secret-manager-command | uv run icpe auth bootstrap-admin \
  --email owner@example.com --tenant-id acme --tenant-name Acme --password-stdin
uv run icpe auth bootstrap-admin --email owner@example.com --tenant-id acme \
  --tenant-name Acme --password-file /run/secrets/icpe-owner-password
```

The CLI rejects `--password-stdin` on an interactive terminal (`isatty()`; omit `--password-stdin` to use the default masked `getpass` prompt), and rejects group/world-readable password files and directories. Never pass a password with `--password`; that option is intentionally unsupported because arguments can be exposed in process listings and shell history.

### Bootstrap and `--ensure`

Without `--ensure`, bootstrap creates one active Tenant, active User, active default Owner membership, and `auth.admin.bootstrapped` audit event atomically. It fails if either the tenant ID or email already exists.

`--ensure` is a strict idempotent no-op only when the requested tenant and email resolve to the same active user, the tenant is active, and that user is its sole active Owner with memberships confined to that tenant. It does not update tenant name, display name, password hash, token version, or membership, and it does not prompt for a password on an already ensured account. If both records do not exist, it creates them. It fails closed for partial tenant/email matches, a different active Owner, a tenant with no active Owner (including empty or only admin/editor membership), an email attached to another tenant/account or a non-owner membership, disabled or suspended users, suspended/invited memberships, and inactive tenants.

Resolve a conflict by inspecting the tenant and account through the approved administrative process; do not edit the database to force the CLI through. Correct the underlying ownership/account state using the authorized recovery process, then retry. The CLI intentionally returns a generic conflict message.

## Password reset

```bash
uv run icpe auth reset-password --email owner@example.com \
  --operator "on-call@example.com" --reason "Verified recovery request"
```

`--operator` and `--reason` are mandatory and must not be blank. Password input uses the same masked prompt, `--password-stdin`, and owner-only `--password-file` options described above. Password reset defaults to `must_change_password=True`; use `--no-must-change-password` only when policy explicitly permits it.

The reset is transactional: it changes the Argon2id password hash, increments `token_version`, revokes every refresh session across all token families with reason `password_reset`, and adds immutable `auth.password.operator_reset` audit data (tenant/user IDs, hashed email, operator, reason, must-change flag, and new token version). Existing access tokens fail the authoritative token-version check, refresh sessions fail, and the user must sign in again with the new password. Unknown email produces a generic failure and records `auth.password.operator_reset_failed` with a hashed email; it does not disclose account existence.

## Troubleshooting and recovery

- **Missing `ICPE_AUTH_DATABASE_URL`:** inject the secret-managed URL into the operator process and retry. Do not substitute `DATABASE_URL` or a migration URL.
- **Permission denied / RLS error:** verify the login is a non-owner `NOSUPERUSER NOBYPASSRLS` member of `icpe_auth_lookup`, and that `0004_internal_auth` has been applied. Do not elevate it to the migration role.
- **Existing-owner conflict:** stop and validate tenant and membership ownership through the approved access review. `--ensure` only accepts the exact active owner state described above.
- **Unexpected command failure:** output is sanitized and does not include tracebacks or credentials. Check service-side database availability and audit-table permissions, preserve the error timestamp, and retry only after confirming the prior transaction rolled back. Bootstrap and reset changes roll back together with their audit event.
- **Lost owner access:** use the reset procedure after independently verifying the requester's identity and recording a specific reason. A successful reset invalidates existing sessions and requires re-login.
