"""Tenant workspace settings service (CP-06 PR3)."""

from __future__ import annotations

from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.config import Settings
from icpe.db.base import utcnow
from icpe.db.models import Site, TenantSettings, new_id
from icpe.repositories.base import EntityNotFoundError
from icpe.schemas.tenant_settings import (
    VIRTUAL_DEFAULT_LOCALE,
    VIRTUAL_DEFAULT_SITE_ID,
    VIRTUAL_DEFAULT_TONE,
    VIRTUAL_DEFAULT_WORKSPACE_DISPLAY_NAME,
    DefaultLocale,
    TenantSettingsRead,
    TenantSettingsUpdateRequest,
)


class TenantSettingsValidationError(ValueError):
    """Raised when a tenant settings update violates domain constraints."""


class TenantSettingsService:
    """Read and atomically update per-tenant workspace settings."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _to_read(self, row: TenantSettings) -> TenantSettingsRead:
        return TenantSettingsRead(
            tenant_id=row.tenant_id,
            workspace_display_name=row.workspace_display_name,
            default_locale=cast(DefaultLocale, row.default_locale),
            default_tone=row.default_tone,
            default_site_id=row.default_site_id,
            media_quota_bytes=self._settings.media_tenant_quota_bytes,
            media_quota_count=self._settings.media_tenant_quota_count,
            updated_at=row.updated_at,
        )

    async def get_settings(self, db: AsyncSession, *, tenant_id: str) -> TenantSettingsRead:
        """Return persisted settings or virtual defaults without writing to the DB."""
        row = (
            await db.execute(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
        ).scalar_one_or_none()
        if row is None:
            return TenantSettingsRead.virtual_defaults(
                tenant_id=tenant_id,
                settings=self._settings,
            )
        return self._to_read(row)

    async def update_settings(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        payload: TenantSettingsUpdateRequest,
    ) -> TenantSettingsRead:
        """Atomically create or update the tenant settings row and return the updated view."""
        fields_set = payload.model_fields_set

        if "default_locale" in fields_set and payload.default_locale is None:
            raise TenantSettingsValidationError("default_locale cannot be null.")
        if "default_tone" in fields_set and payload.default_tone is None:
            raise TenantSettingsValidationError("default_tone cannot be null.")

        if "default_site_id" in fields_set and payload.default_site_id is not None:
            site_id = (
                await db.execute(
                    select(Site.id).where(
                        Site.id == payload.default_site_id,
                        Site.tenant_id == tenant_id,
                    )
                )
            ).scalar_one_or_none()
            if site_id is None:
                raise EntityNotFoundError(f"Site '{payload.default_site_id}' not found")

        now = utcnow()
        insert_values: dict[str, Any] = {
            "id": new_id("tset"),
            "tenant_id": tenant_id,
            "workspace_display_name": (
                payload.workspace_display_name
                if "workspace_display_name" in fields_set
                else VIRTUAL_DEFAULT_WORKSPACE_DISPLAY_NAME
            ),
            "default_locale": (
                payload.default_locale
                if "default_locale" in fields_set and payload.default_locale is not None
                else VIRTUAL_DEFAULT_LOCALE
            ),
            "default_tone": (
                payload.default_tone
                if "default_tone" in fields_set and payload.default_tone is not None
                else VIRTUAL_DEFAULT_TONE
            ),
            "default_site_id": (
                payload.default_site_id
                if "default_site_id" in fields_set
                else VIRTUAL_DEFAULT_SITE_ID
            ),
            "created_at": now,
            "updated_at": now,
        }

        update_values: dict[str, Any] = {"updated_at": now}
        if "workspace_display_name" in fields_set:
            update_values["workspace_display_name"] = payload.workspace_display_name
        if "default_locale" in fields_set:
            update_values["default_locale"] = payload.default_locale
        if "default_tone" in fields_set:
            update_values["default_tone"] = payload.default_tone
        if "default_site_id" in fields_set:
            update_values["default_site_id"] = payload.default_site_id

        dialect_name = db.bind.dialect.name if db.bind is not None else ""
        if dialect_name == "postgresql":
            pg_stmt = (
                pg_insert(TenantSettings)
                .values(**insert_values)
                .on_conflict_do_update(
                    index_elements=[TenantSettings.tenant_id],
                    set_=update_values,
                )
                .returning(TenantSettings)
            )
            row = (await db.execute(pg_stmt)).scalar_one()
        elif dialect_name == "sqlite":
            sqlite_stmt = (
                sqlite_insert(TenantSettings)
                .values(**insert_values)
                .on_conflict_do_update(
                    index_elements=[TenantSettings.tenant_id],
                    set_=update_values,
                )
                .returning(TenantSettings)
            )
            row = (await db.execute(sqlite_stmt)).scalar_one()
        else:
            existing = (
                await db.execute(
                    select(TenantSettings).where(TenantSettings.tenant_id == tenant_id)
                )
            ).scalar_one_or_none()
            if existing is None:
                row = TenantSettings(**insert_values)
                db.add(row)
                await db.flush()
            else:
                for key, value in update_values.items():
                    setattr(existing, key, value)
                await db.flush()
                row = existing

        result = self._to_read(row)
        await db.commit()
        return result
