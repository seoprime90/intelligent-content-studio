import type { AuthTenantSummaryDto, AuthUserDto, LoginResponseDto } from "@/lib/api/icpeClient";

export type AuthStatus = "loading" | "authenticated" | "unauthenticated" | "service_unavailable";

export interface AuthState {
  status: AuthStatus;
  user: AuthUserDto | null;
  activeTenant: AuthTenantSummaryDto | null;
  memberships: AuthTenantSummaryDto[];
  mustChangePassword: boolean;
  webLocksSupported: boolean;
}

export interface AuthContextValue extends AuthState {
  login: (input: {
    email: string;
    password: string;
    tenant_id?: string | null;
  }) => Promise<LoginResponseDto>;
  logout: () => Promise<void>;
  logoutAll: () => Promise<void>;
  switchTenant: (tenantId: string) => Promise<void>;
  changePassword: (input: { current_password: string; new_password: string }) => Promise<void>;
  retryBootstrap: () => Promise<void>;
}
