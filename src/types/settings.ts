/**
 * Frozen TypeScript contracts for CP-06 workspace settings.
 * Mirrors `backend/src/icpe/schemas/tenant_settings.py`.
 */

export type DefaultLocale = "fa-IR" | "en-US";

export interface TenantSettingsDto {
  tenant_id: string;
  workspace_display_name: string | null;
  default_locale: DefaultLocale;
  default_tone: string;
  default_site_id: string | null;
  media_quota_bytes: number;
  media_quota_count: number;
  updated_at: string | null;
}

export interface TenantSettingsUpdateRequestDto {
  workspace_display_name?: string | null;
  default_locale?: DefaultLocale | null;
  default_tone?: string | null;
  default_site_id?: string | null;
}
