import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AiProvidersPanel } from "@/features/ai-providers/AiProvidersPage";
import { AuthProvider } from "@/features/auth/AuthProvider";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { isDemoModeAllowed } from "@/features/auth/demoPolicy";
import { useAuth } from "@/features/auth/useAuth";
import { SiteProvider, useSites } from "@/features/keywords/SiteContext";
import * as hydratedModule from "@/hooks/use-hydrated";
import { clearAccessToken, icpeClient } from "@/lib/api/icpeClient";
import {
  AUTH_BROADCAST_CHANNEL_NAME,
  resetAuthBroadcastForTests,
} from "@/lib/auth/authCoordinator";

class FakeBroadcastChannel {
  static channels = new Map<string, Set<FakeBroadcastChannel>>();
  name: string;
  onmessage: ((event: MessageEvent<unknown>) => void) | null = null;

  constructor(name: string) {
    this.name = name;
    let group = FakeBroadcastChannel.channels.get(name);
    if (!group) {
      group = new Set();
      FakeBroadcastChannel.channels.set(name, group);
    }
    group.add(this);
  }

  postMessage(data: unknown): void {
    const group = FakeBroadcastChannel.channels.get(this.name);
    if (!group) return;
    for (const peer of group) {
      if (peer !== this && peer.onmessage) {
        peer.onmessage({ data } as MessageEvent<unknown>);
      }
    }
  }

  close(): void {
    FakeBroadcastChannel.channels.get(this.name)?.delete(this);
  }
}

function AuthStateProbe() {
  const auth = useAuth();
  return (
    <div>
      <span data-testid="status">{auth.status}</span>
      <span data-testid="email">{auth.user?.email ?? "none"}</span>
      <span data-testid="tenant">{auth.activeTenant?.id ?? "none"}</span>
      <span data-testid="mcp">{String(auth.mustChangePassword)}</span>
      <button
        type="button"
        onClick={() =>
          void auth.changePassword({
            current_password: "OldPassword!123",
            new_password: "NewPassword!456",
          })
        }
      >
        change-pw
      </button>
    </div>
  );
}

function renderWithRoot(ui: ReactNode) {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  act(() => {
    root.render(ui);
  });
  const getByTestId = (id: string): HTMLElement => {
    const el = container.querySelector<HTMLElement>(`[data-testid="${id}"]`);
    if (!el) {
      throw new Error(`Missing element with data-testid="${id}"`);
    }
    return el;
  };
  const unmount = () => {
    act(() => {
      root.unmount();
    });
    container.remove();
  };
  return { getByTestId, unmount };
}

describe("AuthProvider & demoPolicy", () => {
  const cleanups: Array<() => void> = [];

  beforeEach(() => {
    clearAccessToken();
    resetAuthBroadcastForTests();
    FakeBroadcastChannel.channels.clear();
  });

  afterEach(() => {
    while (cleanups.length > 0) {
      cleanups.pop()?.();
    }
    clearAccessToken();
    resetAuthBroadcastForTests();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("never bootstraps or exposes session data before client hydration (SSR safety)", () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(false);
    const getMeSpy = vi.spyOn(icpeClient, "getMe");

    const view = renderWithRoot(
      <AuthProvider>
        <AuthStateProbe />
      </AuthProvider>,
    );
    cleanups.push(view.unmount);

    expect(view.getByTestId("status")).toHaveTextContent("loading");
    expect(view.getByTestId("email")).toHaveTextContent("none");
    expect(getMeSpy).not.toHaveBeenCalled();
  });

  it("bootstraps authenticated session from /api/v1/auth/me after hydration", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/auth/me")) {
          return new Response(
            JSON.stringify({
              user: {
                id: "usr_1",
                email: "owner@example.com",
                display_name: "Owner",
                status: "active",
                must_change_password: true,
                is_platform_admin: false,
                last_login_at: null,
              },
              active_tenant: {
                id: "ten_1",
                name: "Tenant One",
                role: "owner",
                status: "active",
                is_default: true,
              },
              memberships: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const view = renderWithRoot(
      <AuthProvider>
        <AuthStateProbe />
      </AuthProvider>,
    );
    cleanups.push(view.unmount);

    await vi.waitFor(() => {
      expect(view.getByTestId("status")).toHaveTextContent("authenticated");
    });
    expect(view.getByTestId("email")).toHaveTextContent("owner@example.com");
    expect(view.getByTestId("tenant")).toHaveTextContent("ten_1");
    expect(view.getByTestId("mcp")).toHaveTextContent("true");
  });

  it("transitions to unauthenticated on 401 and service_unavailable on backend outage without demo fallback", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "Unauthorized" }), { status: 401 })),
    );

    const view1 = renderWithRoot(
      <AuthProvider>
        <AuthStateProbe />
      </AuthProvider>,
    );

    await vi.waitFor(() => {
      expect(view1.getByTestId("status")).toHaveTextContent("unauthenticated");
    });
    expect(view1.getByTestId("email")).toHaveTextContent("none");
    view1.unmount();

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );

    const view2 = renderWithRoot(
      <AuthProvider>
        <AuthStateProbe />
      </AuthProvider>,
    );
    cleanups.push(view2.unmount);

    await vi.waitFor(() => {
      expect(view2.getByTestId("status")).toHaveTextContent("service_unavailable");
    });
    expect(view2.getByTestId("email")).toHaveTextContent("none");
  });

  it("deduplicates stale re-bootstrap requests and clears state on peer logout", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.stubGlobal("BroadcastChannel", FakeBroadcastChannel);

    let meCalls = 0;
    let resolveSecondMe!: (res: Response) => void;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        if (String(input).endsWith("/auth/me")) {
          meCalls += 1;
          if (meCalls === 1) {
            return Promise.resolve(
              new Response(
                JSON.stringify({
                  user: {
                    id: "usr_1",
                    email: "user@example.com",
                    display_name: "User",
                    status: "active",
                    must_change_password: false,
                    is_platform_admin: false,
                    last_login_at: null,
                  },
                  active_tenant: {
                    id: "ten_1",
                    name: "Tenant One",
                    role: "editor",
                    status: "active",
                    is_default: true,
                  },
                  memberships: [],
                }),
                { status: 200, headers: { "Content-Type": "application/json" } },
              ),
            );
          }
          return new Promise<Response>((resolve) => {
            resolveSecondMe = resolve;
          });
        }
        if (String(input).endsWith("/auth/refresh")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                access_token: "tok-refreshed",
                token_type: "bearer",
                expires_in: 900,
                csrf_token: "csrf-refreshed",
              }),
              { status: 200, headers: { "Content-Type": "application/json" } },
            ),
          );
        }
        return Promise.resolve(new Response(null, { status: 204 }));
      }),
    );

    const onSessionReset = vi.fn();
    const view = renderWithRoot(
      <AuthProvider onSessionReset={onSessionReset}>
        <AuthStateProbe />
      </AuthProvider>,
    );
    cleanups.push(view.unmount);

    await vi.waitFor(() => {
      expect(view.getByTestId("status")).toHaveTextContent("authenticated");
    });

    const peer = new FakeBroadcastChannel(AUTH_BROADCAST_CHANNEL_NAME);
    act(() => {
      peer.postMessage({ type: "AUTH_TENANT_SWITCHED", ts: Date.now(), tenantId: "ten_2" });
      peer.postMessage({ type: "AUTH_REFRESHED", ts: Date.now() });
    });

    // Two rapid stale events must share a single in-flight /auth/me request.
    expect(meCalls).toBe(2);

    await act(async () => {
      resolveSecondMe(
        new Response(
          JSON.stringify({
            user: {
              id: "usr_1",
              email: "user@example.com",
              display_name: "User",
              status: "active",
              must_change_password: false,
              is_platform_admin: false,
              last_login_at: null,
            },
            active_tenant: {
              id: "ten_2",
              name: "Tenant Two",
              role: "admin",
              status: "active",
              is_default: false,
            },
            memberships: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    });

    await vi.waitFor(() => {
      expect(view.getByTestId("tenant")).toHaveTextContent("ten_2");
    });

    act(() => {
      peer.postMessage({ type: "AUTH_LOGOUT", ts: Date.now(), reason: "logout" });
    });
    expect(view.getByTestId("status")).toHaveTextContent("unauthenticated");
    expect(onSessionReset).toHaveBeenCalledTimes(1);
  });

  it("forbids Demo fallback in production mode even if preview flag is set", () => {
    expect(isDemoModeAllowed({ PROD: true, MODE: "production" })).toBe(false);
    expect(
      isDemoModeAllowed({
        PROD: true,
        MODE: "production",
        VITE_ENABLE_DEMO_PREVIEW: "true",
      }),
    ).toBe(false);
    expect(isDemoModeAllowed({ PROD: false, MODE: "development" })).toBe(true);
    expect(isDemoModeAllowed({ PROD: false, MODE: "test" })).toBe(true);
    expect(
      isDemoModeAllowed({
        PROD: false,
        MODE: "staging",
        VITE_ENABLE_DEMO_PREVIEW: "true",
      }),
    ).toBe(true);
    expect(isDemoModeAllowed({ PROD: false, MODE: "staging" })).toBe(false);
  });

  it("blocks Demo fallback in SiteContext and AiProvidersPanel when production policy disallows Demo", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("offline");
      }),
    );

    function SiteProbe() {
      const { mode, sites } = useSites();
      return (
        <div>
          <span data-testid="site-mode">{mode}</span>
          <span data-testid="site-count">{sites.length}</span>
        </div>
      );
    }

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = renderWithRoot(
      <QueryClientProvider client={qc}>
        <SiteProvider>
          <SiteProbe />
        </SiteProvider>
        <AiProvidersPanel />
      </QueryClientProvider>,
    );
    cleanups.push(view.unmount);

    await vi.waitFor(() => {
      expect(view.getByTestId("site-mode")).toHaveTextContent("live");
      expect(view.getByTestId("site-count")).toHaveTextContent("0");
    });
    expect(document.body.textContent).toContain("سرویس بک‌اند در دسترس نیست");
    expect(document.body.textContent).not.toContain("پیش‌نمایش نمایشی");
    expect(document.body.textContent).not.toContain("حالت نمایشی");

    // Switch to the Routing tab and confirm no DemoBadge or Demo content is rendered there either.
    const routingTab = Array.from(document.querySelectorAll<HTMLElement>('[role="tab"]')).find(
      (el) => el.textContent?.includes("مسیریابی"),
    );
    expect(routingTab).toBeDefined();
    act(() => {
      routingTab?.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
      routingTab?.click();
    });
    expect(document.body.textContent).not.toContain("حالت نمایشی");
    expect(document.body.textContent).not.toContain("پیش‌نمایش نمایشی");
  });

  it("schedules proactive refresh from bootstrap, chains next refresh, and stops on failed refresh", async () => {
    vi.useFakeTimers();
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "visible",
    });

    let refreshCount = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/auth/me")) {
          if (refreshCount === 0) {
            return new Response(JSON.stringify({ detail: "Expired" }), { status: 401 });
          }
          return new Response(
            JSON.stringify({
              user: {
                id: "usr_1",
                email: "user@example.com",
                display_name: "User",
                status: "active",
                must_change_password: false,
                is_platform_admin: false,
                last_login_at: null,
              },
              active_tenant: {
                id: "ten_1",
                name: "Tenant One",
                role: "editor",
                status: "active",
                is_default: true,
              },
              memberships: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/auth/refresh")) {
          refreshCount += 1;
          if (refreshCount <= 2) {
            return new Response(
              JSON.stringify({
                access_token: `tok-${refreshCount}`,
                token_type: "bearer",
                expires_in: refreshCount === 1 ? 10 : 20,
                csrf_token: `csrf-${refreshCount}`,
              }),
              { status: 200, headers: { "Content-Type": "application/json" } },
            );
          }
          return new Response(JSON.stringify({ detail: "Revoked" }), { status: 401 });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const view = renderWithRoot(
      <AuthProvider>
        <AuthStateProbe />
      </AuthProvider>,
    );
    cleanups.push(view.unmount);

    await vi.waitFor(() => {
      expect(view.getByTestId("status")).toHaveTextContent("authenticated");
    });
    expect(refreshCount).toBe(1);

    // 80% of 10s = 8000ms -> triggers 2nd refresh (expires_in: 20s).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8000);
    });
    expect(refreshCount).toBe(2);

    // 80% of 20s = 16000ms -> triggers 3rd refresh which returns 401 -> stops & logs out.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(16000);
    });
    expect(refreshCount).toBe(3);
    expect(view.getByTestId("status")).toHaveTextContent("unauthenticated");

    // No duplicate or lingering timers fire afterward.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(refreshCount).toBe(3);
  });

  it("prevents an in-flight bootstrap /auth/me response from restoring a logged-out session", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.stubGlobal("BroadcastChannel", FakeBroadcastChannel);

    let resolveMe!: (res: Response) => void;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        if (String(input).endsWith("/auth/me")) {
          return new Promise<Response>((resolve) => {
            resolveMe = resolve;
          });
        }
        return Promise.resolve(new Response(null, { status: 204 }));
      }),
    );

    const view = renderWithRoot(
      <AuthProvider>
        <AuthStateProbe />
      </AuthProvider>,
    );
    cleanups.push(view.unmount);

    await vi.waitFor(() => {
      expect(resolveMe).toBeDefined();
    });

    // Logout arrives while /auth/me is still in-flight.
    const peer = new FakeBroadcastChannel(AUTH_BROADCAST_CHANNEL_NAME);
    act(() => {
      peer.postMessage({ type: "AUTH_LOGOUT", ts: Date.now(), reason: "logout" });
    });
    expect(view.getByTestId("status")).toHaveTextContent("unauthenticated");

    // Late /auth/me resolution must NOT restore authenticated state.
    await act(async () => {
      resolveMe(
        new Response(
          JSON.stringify({
            user: {
              id: "usr_late",
              email: "late@example.com",
              display_name: "Late",
              status: "active",
              must_change_password: false,
              is_platform_admin: false,
              last_login_at: null,
            },
            active_tenant: {
              id: "ten_1",
              name: "Tenant One",
              role: "owner",
              status: "active",
              is_default: true,
            },
            memberships: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
      await Promise.resolve();
    });

    expect(view.getByTestId("status")).toHaveTextContent("unauthenticated");
    expect(view.getByTestId("email")).toHaveTextContent("none");
  });

  it("transitions to service_unavailable and stops scheduler when proactive refresh rejects on network error", async () => {
    vi.useFakeTimers();
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "visible",
    });

    let refreshCount = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/auth/me")) {
          if (refreshCount === 0) {
            return new Response(JSON.stringify({ detail: "Expired" }), { status: 401 });
          }
          return new Response(
            JSON.stringify({
              user: {
                id: "usr_1",
                email: "user@example.com",
                display_name: "User",
                status: "active",
                must_change_password: false,
                is_platform_admin: false,
                last_login_at: null,
              },
              active_tenant: {
                id: "ten_1",
                name: "Tenant One",
                role: "editor",
                status: "active",
                is_default: true,
              },
              memberships: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/auth/refresh")) {
          refreshCount += 1;
          if (refreshCount === 1) {
            return new Response(
              JSON.stringify({
                access_token: "tok-1",
                token_type: "bearer",
                expires_in: 10,
                csrf_token: "csrf-1",
              }),
              { status: 200, headers: { "Content-Type": "application/json" } },
            );
          }
          throw new TypeError("Network error");
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const view = renderWithRoot(
      <AuthProvider>
        <AuthStateProbe />
      </AuthProvider>,
    );
    cleanups.push(view.unmount);

    await vi.waitFor(() => {
      expect(view.getByTestId("status")).toHaveTextContent("authenticated");
    });
    expect(refreshCount).toBe(1);

    // Proactive refresh at 8s rejects -> must not leave UI authenticated or emit unhandled rejection.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8000);
    });
    expect(refreshCount).toBe(2);
    expect(view.getByTestId("status")).toHaveTextContent("service_unavailable");

    // Scheduler is stopped; no further refreshes fire.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(refreshCount).toBe(2);
  });
});
