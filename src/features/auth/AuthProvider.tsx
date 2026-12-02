import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useHydrated } from "@/hooks/use-hydrated";
import {
  IcpeApiError,
  clearAccessToken,
  icpeClient,
  refreshAccessTokenCoordinated,
} from "@/lib/api/icpeClient";
import {
  createProactiveRefreshController,
  hasWebLocksSupport,
  subscribeAuthEvents,
  subscribeAuthStateStale,
} from "@/lib/auth/authCoordinator";
import { AuthContext } from "./AuthContext";
import type { AuthContextValue, AuthState } from "./authTypes";

const INITIAL_UNAUTHENTICATED: Omit<AuthState, "status" | "webLocksSupported"> = {
  user: null,
  activeTenant: null,
  memberships: [],
  mustChangePassword: false,
};

interface AuthProviderProps {
  children: ReactNode;
  onSessionReset?: (() => void) | undefined;
}

export function AuthProvider({ children, onSessionReset }: AuthProviderProps) {
  const hydrated = useHydrated();
  const [state, setState] = useState<AuthState>(() => ({
    status: "loading",
    ...INITIAL_UNAUTHENTICATED,
    webLocksSupported: hasWebLocksSupport(),
  }));

  const bootstrapInFlightRef = useRef<Promise<void> | null>(null);
  const schedulerRef = useRef<ReturnType<typeof createProactiveRefreshController> | null>(null);

  const resetToUnauthenticated = useCallback(() => {
    schedulerRef.current?.stop();
    clearAccessToken();
    setState((prev) => ({
      ...prev,
      status: "unauthenticated",
      ...INITIAL_UNAUTHENTICATED,
    }));
    onSessionReset?.();
  }, [onSessionReset]);

  const bootstrapSession = useCallback(async () => {
    if (bootstrapInFlightRef.current) {
      return bootstrapInFlightRef.current;
    }

    const run = (async () => {
      try {
        const me = await icpeClient.getMe();
        setState((prev) => ({
          ...prev,
          status: "authenticated",
          user: me.user,
          activeTenant: me.active_tenant,
          memberships: me.memberships,
          mustChangePassword: me.user.must_change_password,
        }));
      } catch (err) {
        if (err instanceof IcpeApiError && (err.status === 401 || err.status === 403)) {
          schedulerRef.current?.stop();
          clearAccessToken();
          setState((prev) => ({
            ...prev,
            status: "unauthenticated",
            ...INITIAL_UNAUTHENTICATED,
          }));
          return;
        }
        schedulerRef.current?.stop();
        setState((prev) => ({
          ...prev,
          status: "service_unavailable",
          ...INITIAL_UNAUTHENTICATED,
        }));
      }
    })().finally(() => {
      bootstrapInFlightRef.current = null;
    });

    bootstrapInFlightRef.current = run;
    return run;
  }, []);

  useEffect(() => {
    const scheduler = createProactiveRefreshController(() => refreshAccessTokenCoordinated());
    schedulerRef.current = scheduler;
    return () => {
      scheduler.stop();
      if (schedulerRef.current === scheduler) {
        schedulerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!hydrated) {
      return;
    }
    setState((prev) => ({
      ...prev,
      webLocksSupported: hasWebLocksSupport(),
    }));
    void bootstrapSession();
  }, [hydrated, bootstrapSession]);

  useEffect(() => {
    if (!hydrated) {
      return;
    }
    const unsubEvents = subscribeAuthEvents((event) => {
      if (event.type === "AUTH_LOGOUT") {
        resetToUnauthenticated();
      }
    });
    const unsubStale = subscribeAuthStateStale((event) => {
      if (event.type === "AUTH_LOGIN" || event.type === "AUTH_TENANT_SWITCHED") {
        clearAccessToken();
      }
      void bootstrapSession();
    });
    return () => {
      unsubEvents();
      unsubStale();
    };
  }, [hydrated, bootstrapSession, resetToUnauthenticated]);

  const login = useCallback(
    async (input: { email: string; password: string; tenant_id?: string | null }) => {
      const res = await icpeClient.login(input);
      setState((prev) => ({
        ...prev,
        status: "authenticated",
        user: res.user,
        activeTenant: res.active_tenant,
        memberships: res.memberships,
        mustChangePassword: res.user.must_change_password,
      }));
      schedulerRef.current?.schedule(res.expires_in);
      return res;
    },
    [],
  );

  const logout = useCallback(async () => {
    try {
      await icpeClient.logout();
    } finally {
      resetToUnauthenticated();
    }
  }, [resetToUnauthenticated]);

  const logoutAll = useCallback(async () => {
    try {
      await icpeClient.logoutAll();
    } finally {
      resetToUnauthenticated();
    }
  }, [resetToUnauthenticated]);

  const switchTenant = useCallback(
    async (tenantId: string) => {
      const res = await icpeClient.switchTenant(tenantId);
      setState((prev) => ({
        ...prev,
        activeTenant: res.active_tenant,
      }));
      schedulerRef.current?.schedule(res.expires_in);
      onSessionReset?.();
    },
    [onSessionReset],
  );

  const changePassword = useCallback(
    async (input: { current_password: string; new_password: string }) => {
      await icpeClient.changePassword(input);
      resetToUnauthenticated();
    },
    [resetToUnauthenticated],
  );

  const retryBootstrap = useCallback(async () => {
    setState((prev) => ({ ...prev, status: "loading" }));
    await bootstrapSession();
  }, [bootstrapSession]);

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      login,
      logout,
      logoutAll,
      switchTenant,
      changePassword,
      retryBootstrap,
    }),
    [state, login, logout, logoutAll, switchTenant, changePassword, retryBootstrap],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
