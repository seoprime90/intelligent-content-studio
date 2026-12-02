import { describe, expect, it, vi, afterEach, beforeEach } from "vitest";
import {
  API_BASE_URL,
  IcpeApiError,
  clearAccessToken,
  getAccessToken,
  icpeClient,
  setAccessToken,
  setRefreshHandler,
} from "@/lib/api/icpeClient";

describe("icpeClient", () => {
  beforeEach(() => {
    clearAccessToken();
    setRefreshHandler(null);
    document.cookie = "icpe_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
    localStorage.clear();
    sessionStorage.clear();
  });

  afterEach(() => {
    clearAccessToken();
    setRefreshHandler(null);
    vi.restoreAllMocks();
  });

  it("maps FastAPI site DTOs and preserves null searchVolume from GSC", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/sites")) {
        return new Response(
          JSON.stringify([
            {
              site_id: "site_live_1",
              tenant_id: "tenant-demo-001",
              name: "Live WP",
              domain: "live.example",
              base_url: "https://live.example",
              cms_type: "wordpress",
              language: "fa",
              status: "active",
              last_sync_at: "2026-11-30T10:00:00Z",
              integrations: [
                {
                  id: "int_1",
                  site_id: "site_live_1",
                  tenant_id: "tenant-demo-001",
                  provider: "wordpress",
                  status: "connected",
                  config_summary: { username: "bot" },
                  has_credentials: true,
                  last_checked_at: null,
                  last_error: null,
                },
                {
                  id: "int_2",
                  site_id: "site_live_1",
                  tenant_id: "tenant-demo-001",
                  provider: "gsc",
                  status: "not_connected",
                  config_summary: {},
                  has_credentials: false,
                  last_checked_at: null,
                  last_error: null,
                },
              ],
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/keywords")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "kw_1",
                site_id: "site_live_1",
                tenant_id: "tenant-demo-001",
                keyword: "کفش کوهنوردی",
                status: "tracked",
                cluster_id: null,
                intent: "informational",
                opportunity_score: 74,
                gsc: { clicks: 20, impressions: 500, ctr: 4.0, position: 6.2 },
                search_volume: null,
                mappings: [],
              },
            ],
            total: 1,
            page: 1,
            page_size: 200,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 404 });
    });

    vi.stubGlobal("fetch", fetchMock);

    const sites = await icpeClient.listSites();
    expect(sites).toHaveLength(1);
    expect(sites[0]!.siteId).toBe("site_live_1");
    expect(sites[0]!.connections.wordpress).toBe("demo_connected");
    expect(sites[0]!.connections.gsc).toBe("not_connected");

    const kws = await icpeClient.listKeywords("site_live_1");
    expect(kws).toHaveLength(1);
    expect(kws[0]!.searchVolume).toBeNull();
    expect(kws[0]!.association).toBe("unassigned");
    expect(kws[0]!.opportunityScore).toBe(74);
  });

  it("sends credentials, in-memory Bearer token, and X-CSRF-Token on state-changing requests without touching browser storage", async () => {
    document.cookie = "icpe_csrf=csrf-token-123; path=/";
    setAccessToken("mem-jwt-token");

    const seen: Array<{
      url: string;
      method: string;
      credentials: RequestCredentials | undefined;
      auth: string | null;
      csrf: string | null;
    }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const headers = new Headers(init?.headers);
        const method = init?.method ?? "GET";
        seen.push({
          url: String(input),
          method,
          credentials: init?.credentials,
          auth: headers.get("Authorization"),
          csrf: headers.get("X-CSRF-Token"),
        });
        if (method === "POST") {
          return new Response(
            JSON.stringify({
              site_id: "site_new",
              tenant_id: "ten_1",
              name: "Test",
              domain: "test.example",
              base_url: "https://test.example",
              cms_type: "wordpress",
              language: "fa",
              status: "active",
              last_sync_at: null,
              integrations: [],
            }),
            { status: 201, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } });
      }),
    );

    await icpeClient.listSites();
    await icpeClient.createSite({ name: "Test", domain: "test.example" });

    expect(seen[0]).toMatchObject({
      url: `${API_BASE_URL}/sites`,
      method: "GET",
      credentials: "include",
      auth: "Bearer mem-jwt-token",
      csrf: null,
    });
    expect(seen[1]).toMatchObject({
      url: `${API_BASE_URL}/sites`,
      method: "POST",
      credentials: "include",
      auth: "Bearer mem-jwt-token",
      csrf: "csrf-token-123",
    });
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    expect(getAccessToken()).toBe("mem-jwt-token");
  });

  it("handles 204 No Content on logout and changePassword without auto-refresh", async () => {
    document.cookie = "icpe_csrf=csrf-abc; path=/";
    setAccessToken("tok-before-pw");

    const calledUrls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        calledUrls.push(String(input));
        return new Response(null, { status: 204 });
      }),
    );

    await icpeClient.changePassword({
      current_password: "OldPassword!123",
      new_password: "NewPassword!456",
    });
    expect(getAccessToken()).toBeNull();
    expect(calledUrls).toEqual([`${API_BASE_URL}/auth/password/change`]);

    await icpeClient.logout();
    expect(calledUrls).toEqual([
      `${API_BASE_URL}/auth/password/change`,
      `${API_BASE_URL}/auth/logout`,
    ]);
  });

  it("normalizes FastAPI 422 validation arrays and structured error codes", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/auth/login")) {
          return new Response(
            JSON.stringify({
              detail: [
                {
                  loc: ["body", "email"],
                  msg: "Valid email address is required.",
                  type: "value_error",
                },
              ],
            }),
            { status: 422, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({
            detail: "Password change required before accessing workspace resources.",
            code: "password_change_required",
          }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    await expect(icpeClient.login({ email: "bad", password: "secret" })).rejects.toMatchObject({
      name: "IcpeApiError",
      status: 422,
      message: "email: Valid email address is required.",
    });

    await expect(icpeClient.listSites()).rejects.toMatchObject({
      status: 403,
      code: "password_change_required",
    });
  });

  it("coordinates a single refresh on concurrent 401s and retries each request at most once", async () => {
    document.cookie = "icpe_csrf=csrf-initial; path=/";
    setAccessToken("expired-tok");

    let refreshCalls = 0;
    let sitesCalls = 0;
    let providersCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const headers = new Headers(init?.headers);
        if (url.endsWith("/auth/refresh")) {
          refreshCalls += 1;
          expect(headers.get("X-CSRF-Token")).toBe("csrf-initial");
          document.cookie = "icpe_csrf=csrf-rotated; path=/";
          return new Response(
            JSON.stringify({
              access_token: "fresh-tok",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-rotated",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/sites")) {
          sitesCalls += 1;
          if (headers.get("Authorization") === "Bearer fresh-tok") {
            return new Response("[]", {
              status: 200,
              headers: { "Content-Type": "application/json" },
            });
          }
          return new Response(JSON.stringify({ detail: "Expired" }), { status: 401 });
        }
        if (url.endsWith("/ai/providers")) {
          providersCalls += 1;
          if (headers.get("Authorization") === "Bearer fresh-tok") {
            return new Response("[]", {
              status: 200,
              headers: { "Content-Type": "application/json" },
            });
          }
          return new Response(JSON.stringify({ detail: "Expired" }), { status: 401 });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const [sites, providers] = await Promise.all([
      icpeClient.listSites(),
      icpeClient.listAiProviders(),
    ]);
    expect(sites).toEqual([]);
    expect(providers).toEqual([]);
    expect(refreshCalls).toBe(1);
    expect(sitesCalls).toBe(2);
    expect(providersCalls).toBe(2);
    expect(getAccessToken()).toBe("fresh-tok");

    // Verify a request that still returns 401 after refresh is not retried more than once.
    let permanent401Calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/auth/refresh")) {
          return new Response(
            JSON.stringify({
              access_token: "still-rejected-tok",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-2",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        permanent401Calls += 1;
        return new Response(JSON.stringify({ detail: "Unauthorized" }), { status: 401 });
      }),
    );

    await expect(icpeClient.listSites()).rejects.toBeInstanceOf(IcpeApiError);
    expect(permanent401Calls).toBe(2);
  });

  it("stores tokens returned by an external refresh handler and keeps single-flight behavior", async () => {
    setAccessToken("stale-tok");
    const externalHandler = vi.fn(async () => "external-refreshed-tok");
    setRefreshHandler(externalHandler);

    vi.stubGlobal(
      "fetch",
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        const headers = new Headers(init?.headers);
        if (headers.get("Authorization") === "Bearer external-refreshed-tok") {
          return new Response("[]", {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(JSON.stringify({ detail: "Expired" }), { status: 401 });
      }),
    );

    const [sitesA, sitesB] = await Promise.all([icpeClient.listSites(), icpeClient.listSites()]);
    expect(sitesA).toEqual([]);
    expect(sitesB).toEqual([]);
    expect(externalHandler).toHaveBeenCalledTimes(1);
    expect(getAccessToken()).toBe("external-refreshed-tok");
  });
});
