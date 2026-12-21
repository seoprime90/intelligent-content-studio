import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { KeywordDashboard, summarizeSyncJob } from "@/features/keywords/KeywordDashboard";
import { ConnectionIndicators } from "@/features/keywords/ConnectionIndicators";
import { parseServiceAccountJson } from "@/features/keywords/SitesPage";
import { KiDataProvider } from "@/features/keywords/ki/KiDataContext";
import {
  KeywordDatabasePage,
  matchesPositionBand,
} from "@/features/keywords/ki/KeywordDatabasePage";
import * as hydratedModule from "@/hooks/use-hydrated";
import { icpeClient } from "@/lib/api/icpeClient";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children, to, ...props }: { children: ReactNode; to?: string }) => (
    <a href={to ?? "#"} {...props}>
      {children}
    </a>
  ),
  useNavigate: () => vi.fn(),
}));

function makeAuthValue(overrides: Partial<AuthContextValue> = {}): AuthContextValue {
  return {
    status: "authenticated",
    user: {
      id: "user-1",
      email: "editor@example.com",
      display_name: "Editor",
      status: "active",
      must_change_password: false,
      is_platform_admin: false,
      last_login_at: null,
    },
    activeTenant: {
      id: "ten-1",
      name: "Demo Tenant",
      role: "editor",
      status: "active",
      is_default: true,
    },
    memberships: [],
    mustChangePassword: false,
    webLocksSupported: true,
    login: vi.fn(),
    logout: vi.fn(),
    logoutAll: vi.fn(),
    switchTenant: vi.fn(),
    changePassword: vi.fn(),
    retryBootstrap: vi.fn(),
    ...overrides,
  };
}

async function flushUi(cycles = 8) {
  for (let i = 0; i < cycles; i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 5));
    });
  }
}

describe("KI-01 Live Keyword Workspace", () => {
  const cleanups: Array<() => void> = [];

  afterEach(() => {
    while (cleanups.length > 0) {
      cleanups.pop()?.();
    }
    vi.restoreAllMocks();
  });

  function renderWorkspace(element: ReactNode) {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    act(() => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <AuthContext.Provider value={makeAuthValue()}>
            <SiteProvider>
              <KiDataProvider>{element}</KiDataProvider>
            </SiteProvider>
          </AuthContext.Provider>
        </QueryClientProvider>,
      );
    });
    const unmount = () => {
      act(() => {
        root.unmount();
      });
      container.remove();
      queryClient.clear();
    };
    cleanups.push(unmount);
    return { container, unmount };
  }

  it("renders live paginated keywords, searches via backend, and opens live detail sheet without DemoBadge", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);

    vi.spyOn(icpeClient, "health").mockResolvedValue({
      status: "ok",
      database: "ok",
      redis: "ok",
      nine_router_configured: false,
    });
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([
      {
        siteId: "site-live-1",
        tenantId: "ten-1",
        name: "Live Store",
        domain: "store.example",
        status: "active",
        lastSyncAt: "2026-12-01T10:00:00Z",
        connections: {
          wordpress: "demo_connected",
          gsc: "demo_connected",
          rankmath: "demo_connected",
        },
      },
    ]);
    vi.spyOn(icpeClient, "listInventory").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listKeywords").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listIntents").mockResolvedValue([]);
    vi.spyOn(icpeClient, "getClusterWorkspace").mockResolvedValue({
      version: 1,
      clusters: [
        {
          id: "cl-1",
          siteId: "site-live-1",
          tenantId: "ten-1",
          name: "تجهیزات سفر",
          primaryTopic: "کوله و چادر",
          keywordIds: ["kw-1"],
          confidence: 0.9,
          status: "approved",
        },
      ],
      history: [],
    });

    const listKeywordsPageSpy = vi
      .spyOn(icpeClient, "listKeywordsPage")
      .mockImplementation(async (_siteId, query) => {
        if (query?.search === "کفش") {
          return {
            items: [
              {
                id: "kw-2",
                siteId: "site-live-1",
                tenantId: "ten-1",
                keyword: "کفش کوهنوردی",
                association: "unassigned",
                contentId: null,
                clusterId: null,
                clusterName: null,
                intent: "informational",
                gsc: { clicks: 12, impressions: 300, ctr: 4.0, position: 8.5 },
                gscPeriodStart: "2026-11-01",
                gscPeriodEnd: "2026-11-28",
                opportunityScore: 68,
                opportunityBreakdown: { impressions: 30 },
                status: "new",
                searchVolume: null,
                mappings: [],
              },
            ],
            total: 1,
            page: 1,
            pageSize: query.pageSize ?? 10,
          };
        }

        if (query?.page === 2) {
          return {
            items: [
              {
                id: "kw-2",
                siteId: "site-live-1",
                tenantId: "ten-1",
                keyword: "کفش کوهنوردی",
                association: "unassigned",
                contentId: null,
                clusterId: null,
                clusterName: null,
                intent: "informational",
                gsc: { clicks: 12, impressions: 300, ctr: 4.0, position: 8.5 },
                opportunityScore: 68,
                opportunityBreakdown: {},
                status: "new",
                searchVolume: null,
                mappings: [],
              },
            ],
            total: 11,
            page: 2,
            pageSize: query.pageSize ?? 10,
          };
        }

        return {
          items: [
            {
              id: "kw-1",
              siteId: "site-live-1",
              tenantId: "ten-1",
              keyword: "کوله پشتی کوهنوردی",
              sourceName: "gsc",
              association: "primary",
              contentId: "pg-1",
              clusterId: "cl-1",
              clusterName: "تجهیزات سفر",
              intent: "commercial",
              gsc: { clicks: 85, impressions: 1400, ctr: 6.07, position: 4.2 },
              gscPeriodStart: "2026-11-01",
              gscPeriodEnd: "2026-11-28",
              opportunityScore: 84,
              opportunityBreakdown: { impressions: 44, position: 40 },
              status: "tracked",
              searchVolume: null,
              mappings: [
                {
                  id: "map-1",
                  siteId: "site-live-1",
                  tenantId: "ten-1",
                  pageId: "pg-1",
                  pageTitle: "راهنمای کوله پشتی",
                  pageUrl: "https://store.example/backpack",
                  keywordId: "kw-1",
                  keyword: "کوله پشتی کوهنوردی",
                  role: "primary",
                  source: "manual",
                  confidence: 1,
                  reviewStatus: "approved",
                  reviewedBy: null,
                  reviewedAt: null,
                },
              ],
            },
          ],
          total: 11,
          page: 1,
          pageSize: 10,
        };
      });

    const getMetricsSpy = vi.spyOn(icpeClient, "getKeywordMetrics").mockResolvedValue([
      {
        metricDate: "2026-11-15",
        periodStart: "2026-11-01",
        periodEnd: "2026-11-28",
        pageId: "pg-1",
        clicks: 85,
        impressions: 1400,
        ctr: 6.07,
        avgPosition: 4.2,
        source: "gsc",
      },
    ]);

    const { container } = renderWorkspace(<KeywordDatabasePage />);
    await flushUi(10);

    expect(container.textContent).toContain("کوله پشتی کوهنوردی");
    expect(container.textContent).toContain("تجهیزات سفر");
    expect(container.textContent).toContain("منبع داده:");
    expect(container.textContent).toContain("FastAPI / PostgreSQL");
    expect(container.textContent).toContain("آخرین همگام‌سازی:");
    expect(container.textContent).not.toContain("داده نمایشی");
    expect(container.textContent).not.toContain("نمایشی");
    expect(listKeywordsPageSpy).toHaveBeenCalledWith(
      "site-live-1",
      expect.objectContaining({ page: 1, pageSize: 10, sortBy: "score", sortDir: "desc" }),
    );

    // Click row to open live keyword detail sheet
    const row = container.querySelector("tbody tr");
    expect(row).not.toBeNull();
    await act(async () => {
      row!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await flushUi(6);

    expect(getMetricsSpy).toHaveBeenCalledWith("site-live-1", "kw-1");
    expect(document.body.textContent).toContain("راهنمای کوله پشتی");
    expect(document.body.textContent).toContain("Google Search Console");
    expect(document.body.textContent).toContain("جزئیات و معیارهای کلمه کلیدی");
    expect(document.body.textContent).not.toContain("یک معیار نمایشی است");

    // Close sheet (press Escape)
    await act(async () => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    await flushUi(4);

    // Click next page
    const nextBtn = container.querySelector<HTMLButtonElement>('button[aria-label="صفحه بعد"]');
    expect(nextBtn).not.toBeNull();
    expect(nextBtn!.disabled).toBe(false);
    await act(async () => {
      nextBtn!.click();
    });
    await flushUi(6);
    expect(listKeywordsPageSpy).toHaveBeenCalledWith(
      "site-live-1",
      expect.objectContaining({ page: 2, pageSize: 10 }),
    );
    expect(container.textContent).toContain("کفش کوهنوردی");

    // Search resets to page 1 and queries backend
    const searchInput = container.querySelector<HTMLInputElement>('input[aria-label="جستجو"]');
    expect(searchInput).not.toBeNull();
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(searchInput, "کفش");
      searchInput!.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await flushUi(6);
    expect(listKeywordsPageSpy).toHaveBeenCalledWith(
      "site-live-1",
      expect.objectContaining({ search: "کفش", page: 1 }),
    );
  });

  it("falls back to clearly labelled demo mode when backend is unreachable and demo mode is allowed", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(true);
    vi.spyOn(icpeClient, "health").mockRejectedValue(new Error("offline"));

    const { container } = renderWorkspace(<KeywordDatabasePage />);
    await flushUi(10);

    expect(container.textContent).toContain("داده نمایشی");
    expect(container.textContent).toContain("بهترین کفش کوهنوردی");
  });

  it.each([
    { position: 3.5, expected: "4-10" as const },
    { position: 4, expected: "4-10" as const },
    { position: 10, expected: "4-10" as const },
    { position: 10.5, expected: "11-20" as const },
    { position: 11, expected: "11-20" as const },
    { position: 20, expected: "11-20" as const },
    { position: 20.1, expected: "20+" as const },
  ])("maps boundary position $position exclusively to band $expected", ({ position, expected }) => {
    const bands = ["1-3", "4-10", "11-20", "20+"] as const;
    for (const band of bands) {
      expect(matchesPositionBand(position, band)).toBe(band === expected);
    }
  });

  it("triggers SEO Intelligence analysis and surfaces both success and error states in KeywordDashboard", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);
    vi.spyOn(icpeClient, "health").mockResolvedValue({
      status: "ok",
      database: "ok",
      redis: "ok",
      nine_router_configured: false,
    });
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([
      {
        siteId: "site-live-1",
        tenantId: "ten-1",
        name: "سایت تست",
        domain: "test.example",
        status: "active",
        connections: {
          wordpress: "demo_connected",
          rankmath: "demo_connected",
          gsc: "demo_connected",
        },
        lastSyncAt: null,
      },
    ]);
    vi.spyOn(icpeClient, "getSiteDashboard").mockResolvedValue({
      kpis: {
        indexed_pages: 5,
        keywords: 12,
        clusters: 2,
        content_opportunities: 1,
        update_opportunities: 0,
        cannibalization_issues: 0,
      },
      trend: [],
      recentSyncs: [],
      topOpportunities: [],
    });
    const classifySpy = vi
      .spyOn(icpeClient, "classifyIntents")
      .mockResolvedValue({ classified: 12 });
    const clusterSpy = vi.spyOn(icpeClient, "autoCluster").mockResolvedValue({});
    const analyzeSpy = vi.spyOn(icpeClient, "runAnalysis").mockResolvedValue({
      keywords_scored: 12,
      cannibalization_issues: 1,
      content_gaps: 2,
      weak_pages: 0,
      duration_ms: 999,
    });

    const { container } = renderWorkspace(<KeywordDashboard />);
    await flushUi(10);

    const btn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تحلیل هوشمندی سئو"),
    );
    expect(btn).toBeTruthy();

    await act(async () => {
      btn!.click();
    });
    await flushUi(6);

    expect(classifySpy).toHaveBeenCalledWith("site-live-1");
    expect(clusterSpy).toHaveBeenCalledWith("site-live-1");
    expect(analyzeSpy).toHaveBeenCalledWith("site-live-1");
    expect(container.textContent).toContain("تحلیل هوشمندی سئو با موفقیت انجام شد");
    // Explicit finding keys only: 1 + 2 + 0 = 3 (ignores keywords_scored=12 and duration_ms=999)
    expect(container.textContent).toContain("۳ نتیجه/فرصت جدید");

    // Empty-data state surfaces Persian guidance message
    classifySpy.mockResolvedValueOnce({ classified: 0 });
    analyzeSpy.mockResolvedValueOnce({
      keywords_scored: 0,
      cannibalization_issues: 0,
      content_gaps: 0,
      weak_pages: 0,
    });
    await act(async () => {
      btn!.click();
    });
    await flushUi(6);
    expect(container.textContent).toContain(
      "تحلیل انجام شد، اما هنوز کلمه کلیدی یا صفحه همگام‌سازی‌شده‌ای برای تحلیل وجود ندارد.",
    );

    // Failure case surfaces Persian error message
    classifySpy.mockRejectedValueOnce(new Error("سرویس موقتاً در دسترس نیست"));
    await act(async () => {
      btn!.click();
    });
    await flushUi(6);

    const alert = container.querySelector('[role="alert"]');
    expect(alert).not.toBeNull();
    expect(alert!.textContent).toContain("خطا در تحلیل هوشمندی سئو");
  });

  it("renders distinct Rank Math indicator states accurately in live mode", async () => {
    const baseSite = {
      siteId: "s-1",
      tenantId: "t-1",
      name: "Site",
      domain: "example.com",
      status: "active" as const,
      lastSyncAt: null,
    };

    const cases = [
      { rankmath: "demo_connected" as const, expected: "متصل" },
      { rankmath: "unavailable" as const, expected: "پلاگین یافت نشد" },
      { rankmath: "error" as const, expected: "خطای اتصال" },
      { rankmath: "not_connected" as const, expected: "متصل نیست" },
    ];

    for (const c of cases) {
      const { container } = renderWorkspace(
        <ConnectionIndicators
          mode="live"
          site={{
            ...baseSite,
            connections: {
              wordpress: "demo_connected",
              rankmath: c.rankmath,
              gsc: "not_connected",
            },
          }}
        />,
      );
      await flushUi(2);
      expect(container.textContent).toContain(c.expected);
    }
  });

  it("parses valid and double-stringified GSC Service Account JSON and rejects non-objects", () => {
    const obj = { type: "service_account", client_email: "svc@test.example" };
    expect(parseServiceAccountJson(JSON.stringify(obj))).toEqual(obj);
    expect(parseServiceAccountJson(JSON.stringify(JSON.stringify(obj)))).toEqual(obj);
    expect(() => parseServiceAccountJson("[]")).toThrow();
    expect(() => parseServiceAccountJson("null")).toThrow();
    expect(() => parseServiceAccountJson("123")).toThrow();
    expect(() => parseServiceAccountJson(JSON.stringify('"plain-string"'))).toThrow();
  });

  it("never shows false success for failed, partial, or empty SyncJob results returned with HTTP 201", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);

    vi.spyOn(icpeClient, "health").mockResolvedValue({
      status: "ok",
      database: "ok",
      redis: "ok",
      nine_router_configured: false,
    });
    const listSitesSpy = vi.spyOn(icpeClient, "listSites").mockResolvedValue([
      {
        siteId: "site-sync-1",
        tenantId: "ten-1",
        name: "سایت تست همگام‌سازی",
        domain: "sync.example",
        status: "active",
        connections: {
          wordpress: "demo_connected",
          rankmath: "demo_connected",
          gsc: "demo_connected",
        },
        lastSyncAt: null,
      },
    ]);
    vi.spyOn(icpeClient, "getSiteDashboard").mockResolvedValue({
      kpis: {
        indexed_pages: 0,
        keywords: 0,
        clusters: 0,
        content_opportunities: 0,
        update_opportunities: 0,
        cannibalization_issues: 0,
      },
      trend: [],
      recentSyncs: [
        {
          id: "job-prev-1",
          siteId: "site-sync-1",
          tenantId: "ten-1",
          jobType: "full_sync",
          status: "failed",
          periodStart: "2026-11-23",
          periodEnd: "2026-12-21",
          triggeredBy: "admin",
          itemsDiscovered: 0,
          itemsUpserted: 0,
          errorMessage: "wordpress: HTTP 500",
          startedAt: "2026-12-21T10:00:00Z",
          finishedAt: "2026-12-21T10:00:05Z",
          createdAt: "2026-12-21T10:00:00Z",
          history: [],
        },
      ],
      topOpportunities: [],
    });

    const triggerSpy = vi.spyOn(icpeClient, "triggerSync").mockResolvedValueOnce({
      id: "job-fail-1",
      siteId: "site-sync-1",
      tenantId: "ten-1",
      jobType: "full_sync",
      status: "failed",
      periodStart: "2026-11-23",
      periodEnd: "2026-12-21",
      triggeredBy: "admin",
      itemsDiscovered: 0,
      itemsUpserted: 0,
      errorMessage: "wordpress: HTTP 500; gsc: HTTP 503",
      startedAt: "2026-12-21T10:05:00Z",
      finishedAt: "2026-12-21T10:05:05Z",
      createdAt: "2026-12-21T10:05:00Z",
      history: [
        {
          id: "h-1",
          provider: "wordpress",
          action: "fetch_content",
          status: "error",
          recordsRead: 0,
          recordsWritten: 0,
          details: { error: "WordPress HTTP 500" },
          recordedAt: "2026-12-21T10:05:02Z",
        },
      ],
    });

    const { container } = renderWorkspace(<KeywordDashboard />);
    await flushUi(10);
    // Recent sync error is visible
    expect(container.textContent).toContain("wordpress: HTTP 500");
    expect(container.textContent).toContain("ناموفق");

    const syncBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("همگام‌سازی سایت"),
    );
    expect(syncBtn).toBeTruthy();

    await act(async () => {
      syncBtn!.click();
    });
    await flushUi(8);

    expect(triggerSpy).toHaveBeenCalledWith("site-sync-1", "full_sync");
    expect(listSitesSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(container.textContent).not.toContain("همگام‌سازی با موفقیت کامل شد");
    expect(container.textContent).toContain("همگام‌سازی ناموفق بود");
    expect(container.textContent).toContain("WordPress HTTP 500");

    const partialRes = summarizeSyncJob({
      id: "j-p",
      siteId: "s",
      tenantId: "t",
      jobType: "full_sync",
      status: "partial",
      periodStart: null,
      periodEnd: null,
      triggeredBy: "u",
      itemsDiscovered: 10,
      itemsUpserted: 10,
      errorMessage: "wordpress: HTTP 500",
      startedAt: null,
      finishedAt: null,
      createdAt: "2026-12-21T10:00:00Z",
      history: [
        {
          id: "h-wp",
          provider: "wordpress",
          action: "fetch_content",
          status: "error",
          recordsRead: 0,
          recordsWritten: 0,
          details: { error: "HTTP 500" },
          recordedAt: "2026-12-21T10:00:00Z",
        },
        {
          id: "h-gsc",
          provider: "gsc",
          action: "fetch_performance",
          status: "success",
          recordsRead: 10,
          recordsWritten: 10,
          details: {},
          recordedAt: "2026-12-21T10:00:01Z",
        },
      ],
    });
    expect(partialRes.state).toBe("partial");
    expect(partialRes.tone).toBe("warning");
    expect(partialRes.message).toContain("Google Search Console");
    expect(partialRes.message).toContain("HTTP 500");

    const emptyRes = summarizeSyncJob({
      id: "j-e",
      siteId: "s",
      tenantId: "t",
      jobType: "full_sync",
      status: "completed",
      periodStart: null,
      periodEnd: null,
      triggeredBy: "u",
      itemsDiscovered: 0,
      itemsUpserted: 0,
      errorMessage: null,
      startedAt: null,
      finishedAt: null,
      createdAt: "2026-12-21T10:00:00Z",
      history: [],
    });
    expect(emptyRes.state).toBe("empty");
    expect(emptyRes.tone).toBe("warning");

    const okRes = summarizeSyncJob({
      id: "j-ok",
      siteId: "s",
      tenantId: "t",
      jobType: "full_sync",
      status: "completed",
      periodStart: null,
      periodEnd: null,
      triggeredBy: "u",
      itemsDiscovered: 5,
      itemsUpserted: 5,
      errorMessage: null,
      startedAt: null,
      finishedAt: null,
      createdAt: "2026-12-21T10:00:00Z",
      history: [],
    });
    expect(okRes.state).toBe("done");
    expect(okRes.tone).toBe("success");
    expect(okRes.message).toContain("همگام‌سازی با موفقیت کامل شد");
  });
});
