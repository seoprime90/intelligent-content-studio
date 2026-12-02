import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  clearAccessToken,
  getAccessToken,
  icpeClient,
  refreshAccessTokenCoordinated,
  setAccessToken,
  setRefreshHandler,
} from "@/lib/api/icpeClient";
import {
  AUTH_BROADCAST_CHANNEL_NAME,
  AUTH_LOCK_NAME,
  createProactiveRefreshController,
  hasWebLocksSupport,
  resetAuthBroadcastForTests,
  subscribeAuthStateStale,
  withAuthLock,
} from "@/lib/auth/authCoordinator";

class FakeBroadcastChannel {
  static channels = new Map<string, Set<FakeBroadcastChannel>>();
  name: string;
  onmessage: ((event: MessageEvent<unknown>) => void) | null = null;
  posted: unknown[] = [];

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
    this.posted.push(data);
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

describe("authCoordinator & multi-tab coordination", () => {
  beforeEach(() => {
    clearAccessToken();
    setRefreshHandler(null);
    resetAuthBroadcastForTests();
    FakeBroadcastChannel.channels.clear();
    document.cookie = "icpe_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
  });

  afterEach(() => {
    clearAccessToken();
    setRefreshHandler(null);
    resetAuthBroadcastForTests();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("serializes all six cookie-mutating operations under icpe-auth-refresh and reads CSRF inside the lock", async () => {
    const lockCalls: string[] = [];
    let lockQueue = Promise.resolve();

    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: {
        request: vi.fn((name: string, cb: () => Promise<unknown>) => {
          lockCalls.push(name);
          const run = lockQueue.then(() => cb());
          lockQueue = run.then(
            () => undefined,
            () => undefined,
          );
          return run;
        }),
      },
    });

    document.cookie = "icpe_csrf=csrf-initial; path=/";
    const seenCsrf: Array<{ path: string; csrf: string | null }> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const headers = new Headers(init?.headers);
        seenCsrf.push({ path: url, csrf: headers.get("X-CSRF-Token") });

        if (url.endsWith("/auth/login")) {
          document.cookie = "icpe_csrf=csrf-after-login; path=/";
          return new Response(
            JSON.stringify({
              access_token: "tok-login",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-after-login",
              user: {
                id: "u1",
                email: "u@example.com",
                display_name: "User",
                status: "active",
                must_change_password: false,
                is_platform_admin: false,
                last_login_at: null,
              },
              active_tenant: {
                id: "ten_1",
                name: "Tenant 1",
                role: "owner",
                status: "active",
                is_default: true,
              },
              memberships: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/auth/refresh")) {
          document.cookie = "icpe_csrf=csrf-after-refresh; path=/";
          return new Response(
            JSON.stringify({
              access_token: "tok-refresh",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-after-refresh",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/auth/switch-tenant")) {
          document.cookie = "icpe_csrf=csrf-after-switch; path=/";
          return new Response(
            JSON.stringify({
              access_token: "tok-switch",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-after-switch",
              active_tenant: {
                id: "ten_2",
                name: "Tenant 2",
                role: "admin",
                status: "active",
                is_default: false,
              },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(null, { status: 204 });
      }),
    );

    await Promise.all([
      icpeClient.login({ email: "u@example.com", password: "StrongPassword!123" }),
      icpeClient.refresh(),
      icpeClient.switchTenant("ten_2"),
      icpeClient.logout(),
      icpeClient.logoutAll(),
      icpeClient.changePassword({
        current_password: "StrongPassword!123",
        new_password: "NewPassword!456",
      }),
    ]);

    expect(lockCalls).toEqual(Array(6).fill(AUTH_LOCK_NAME));
    expect(seenCsrf.find((item) => item.path.endsWith("/auth/refresh"))?.csrf).toBe(
      "csrf-after-login",
    );
    expect(seenCsrf.find((item) => item.path.endsWith("/auth/switch-tenant"))?.csrf).toBe(
      "csrf-after-refresh",
    );
    expect(seenCsrf.find((item) => item.path.endsWith("/auth/logout"))?.csrf).toBe(
      "csrf-after-switch",
    );
  });

  it("broadcasts metadata-only events over BroadcastChannel and clears local token on peer logout", async () => {
    vi.stubGlobal("BroadcastChannel", FakeBroadcastChannel);
    const peerChannel = new FakeBroadcastChannel(AUTH_BROADCAST_CHANNEL_NAME);
    const receivedFromClient: unknown[] = [];
    peerChannel.onmessage = (e) => {
      receivedFromClient.push(e.data);
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              access_token: "secret-access-token",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "secret-csrf-token",
              user: {
                id: "u1",
                email: "u@example.com",
                display_name: "User",
                status: "active",
                must_change_password: false,
                is_platform_admin: false,
                last_login_at: null,
              },
              active_tenant: {
                id: "ten_1",
                name: "Tenant 1",
                role: "owner",
                status: "active",
                is_default: true,
              },
              memberships: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    await icpeClient.login({ email: "u@example.com", password: "StrongPassword!123" });
    expect(getAccessToken()).toBe("secret-access-token");

    expect(receivedFromClient).toHaveLength(1);
    const serialized = JSON.stringify(receivedFromClient[0]);
    expect(serialized).not.toContain("secret-access-token");
    expect(serialized).not.toContain("secret-csrf-token");
    expect(serialized).not.toContain("StrongPassword!123");
    expect(receivedFromClient[0]).toMatchObject({ type: "AUTH_LOGIN", tenantId: "ten_1" });

    // Peer tab broadcasts AUTH_LOGOUT -> current tab clears in-memory access token.
    peerChannel.postMessage({ type: "AUTH_LOGOUT", ts: Date.now(), reason: "logout" });
    expect(getAccessToken()).toBeNull();
  });

  it("defers proactive refresh while hidden and runs it when tab becomes visible", async () => {
    vi.useFakeTimers();
    let visibility: DocumentVisibilityState = "hidden";
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => visibility,
    });

    const onRefresh = vi.fn(async () => "tok");
    const scheduler = createProactiveRefreshController(onRefresh);
    scheduler.schedule(10); // 80% = 8s

    await vi.advanceTimersByTimeAsync(9000);
    expect(onRefresh).not.toHaveBeenCalled();

    visibility = "visible";
    document.dispatchEvent(new Event("visibilitychange"));
    expect(onRefresh).toHaveBeenCalledTimes(1);

    scheduler.stop();
  });

  it("falls back to an in-tab mutex when Web Locks are unavailable", async () => {
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: undefined,
    });
    expect(hasWebLocksSupport()).toBe(false);

    const events: string[] = [];
    const p1 = withAuthLock(async () => {
      events.push("start-1");
      await new Promise((r) => setTimeout(r, 10));
      events.push("end-1");
    });
    const p2 = withAuthLock(async () => {
      events.push("start-2");
      events.push("end-2");
    });

    await Promise.all([p1, p2]);
    expect(events).toEqual(["start-1", "end-1", "start-2", "end-2"]);
    setAccessToken(null);
  });

  it("notifies stale listeners on peer AUTH_LOGIN, AUTH_REFRESHED, and AUTH_TENANT_SWITCHED without exposing tokens", () => {
    vi.stubGlobal("BroadcastChannel", FakeBroadcastChannel);
    const peerChannel = new FakeBroadcastChannel(AUTH_BROADCAST_CHANNEL_NAME);
    const staleEvents: string[] = [];
    const unsubscribe = subscribeAuthStateStale((event) => {
      staleEvents.push(event.type);
    });

    setAccessToken("active-tok");
    peerChannel.postMessage({ type: "AUTH_LOGIN", ts: Date.now(), tenantId: "ten_1" });
    peerChannel.postMessage({ type: "AUTH_REFRESHED", ts: Date.now() });
    peerChannel.postMessage({ type: "AUTH_TENANT_SWITCHED", ts: Date.now(), tenantId: "ten_2" });
    expect(staleEvents).toEqual(["AUTH_LOGIN", "AUTH_REFRESHED", "AUTH_TENANT_SWITCHED"]);
    expect(getAccessToken()).toBe("active-tok");

    peerChannel.postMessage({ type: "AUTH_LOGOUT", ts: Date.now(), reason: "logout" });
    expect(staleEvents).toEqual(["AUTH_LOGIN", "AUTH_REFRESHED", "AUTH_TENANT_SWITCHED"]);
    expect(getAccessToken()).toBeNull();
    unsubscribe();
  });

  it("serializes external refresh handler under a single icpe-auth-refresh Web Lock without nested acquisition", async () => {
    const lockRequests: string[] = [];
    let activeLocks = 0;

    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: {
        request: vi.fn(async (name: string, cb: () => Promise<unknown>) => {
          lockRequests.push(name);
          if (activeLocks > 0) {
            throw new Error("Nested lock acquisition detected");
          }
          activeLocks += 1;
          try {
            return await cb();
          } finally {
            activeLocks -= 1;
          }
        }),
      },
    });

    setRefreshHandler(async () => "ext-locked-tok");
    const token = await refreshAccessTokenCoordinated();
    expect(token).toBe("ext-locked-tok");
    expect(getAccessToken()).toBe("ext-locked-tok");
    expect(lockRequests).toEqual([AUTH_LOCK_NAME]);

    // Built-in refresh path also acquires the lock once without nesting.
    setRefreshHandler(null);
    document.cookie = "icpe_csrf=csrf-locked; path=/";
    let observedCsrf: string | null = null;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        observedCsrf = new Headers(init?.headers).get("X-CSRF-Token");
        return new Response(
          JSON.stringify({
            access_token: "raw-locked-tok",
            token_type: "bearer",
            expires_in: 900,
            csrf_token: "csrf-next",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    const rawToken = await refreshAccessTokenCoordinated();
    expect(rawToken).toBe("raw-locked-tok");
    expect(observedCsrf).toBe("csrf-locked");
    expect(lockRequests).toEqual([AUTH_LOCK_NAME, AUTH_LOCK_NAME]);
  });
});
