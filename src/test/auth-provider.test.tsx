import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "@/features/auth/AuthProvider";
import { isDemoModeAllowed } from "@/features/auth/demoPolicy";
import { useAuth } from "@/features/auth/useAuth";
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
});
