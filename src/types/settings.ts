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

export type TenantRole = "owner" | "admin" | "editor" | "viewer";
export type TenantMemberStatus = "active" | "invited" | "suspended";
export type TenantMemberStatusUpdate = "active" | "suspended";
export type TenantInvitationKind = "existing_user" | "new_user";

export interface TenantMemberDto {
  user_id: string;
  email: string;
  display_name: string;
  role: TenantRole;
  status: TenantMemberStatus;
  user_status: string;
  is_default: boolean;
  invited_by: string | null;
  last_login_at: string | null;
  created_at: string;
}

export interface TenantMemberUpdateRequestDto {
  role?: TenantRole | null;
  status?: TenantMemberStatusUpdate | null;
}

export interface TenantInvitationCreateRequestDto {
  email: string;
  role: TenantRole;
}

export interface TenantInvitationDto {
  id: string;
  tenant_id: string;
  email: string;
  role: TenantRole;
  kind: TenantInvitationKind;
  invited_by: string | null;
  expires_at: string;
  accepted_at: string | null;
  created_at: string;
}

export interface TenantInvitationCreateResponseDto {
  invitation: TenantInvitationDto;
  one_time_invite_token: string | null;
}
