import { describe, expect, it, vi, afterEach } from "vitest";
import { icpeClient } from "@/lib/api/icpeClient";

describe("icpeClient", () => {
  afterEach(() => {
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
});
