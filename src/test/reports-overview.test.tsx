import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { OverviewPage } from "@/features/overview/OverviewPage";
import { ReportsPage } from "@/features/reports/ReportsPage";
import * as hydratedModule from "@/hooks/use-hydrated";
import { icpeClient } from "@/lib/api/icpeClient";
import type {
  AiCostsReportDto,
  OverviewReportDto,
  ProductionReportDto,
  SearchReportDto,
} from "@/types/reports";

function makeAuthValue(
  role: "owner" | "admin" | "editor" | "viewer" = "editor",
  overrides: Partial<AuthContextValue> = {},
): AuthContextValue {
  return {
    status: "authenticated",
    user: {
      id: "user-1",
      email: "user@example.com",
      display_name: "کاربر آزمایشی",
      status: "active",
      must_change_password: false,
      is_platform_admin: false,
      last_login_at: null,
    },
    activeTenant: {
      id: "ten-1",
      name: "فضای کاری آزمایشی",
      role,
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

const SAMPLE_OVERVIEW: OverviewReportDto = {
  tenant_id: "ten-1",
  generated_at: "2026-12-08T08:00:00Z",
  kpis: {
    total_projects: 18,
    projects_by_stage: [
      { stage: "drafting", count: 7 },
      { stage: "ready", count: 5 },
      { stage: "published", count: 6 },
    ],
    articles_generated: 42,
    articles_approved: 31,
    wp_drafts_synced: 19,
    wp_drafts_attention: 2,
    media_assets_active: 54,
    media_bytes_used: 12_582_912,
    media_quota_bytes: 104_857_600,
    media_quota_count: 500,
  },
  recent_projects: [
    {
      id: "proj-live-1",
      tenant_id: "ten-1",
      site_id: "site-live-1",
      title: "پروژه زنده راهنمای سئو",
      status: "ready",
      updated_at: "2026-12-08T07:30:00Z",
    },
  ],
  recent_activity: [
    {
      id: "act-live-1",
      tenant_id: "ten-1",
      event_type: "article.approved",
      actor: "سارا محمدی",
      target: "مقاله سئو فنی",
      created_at: "2026-12-08T07:45:00Z",
    },
  ],
  service_health: {
    postgresql: "ok",
    redis: "ok",
    minio: "degraded",
    ai_providers_configured: 2,
  },
};

const SAMPLE_PRODUCTION: ProductionReportDto = {
  tenant_id: "ten-1",
  site_id: null,
  date_from: "2026-11-08",
  date_to: "2026-12-08",
  throughput_series: [
    { date: "2026-12-01", briefs_created: 5, articles_generated: 4, wp_drafts_synced: 3 },
  ],
  wp_delivery_summary: {
    synced: 14,
    pending: 3,
    failed: 1,
    requires_attention: 2,
  },
};

const SAMPLE_SEARCH: SearchReportDto = {
  tenant_id: "ten-1",
  site_id: null,
  date_from: "2026-11-08",
  date_to: "2026-12-08",
  totals: {
    clicks: 2345,
    impressions: 51200,
    avg_ctr: 0.0458,
    avg_position: 9.3,
  },
  daily_series: [
    { date: "2026-12-01", clicks: 410, impressions: 9200, avg_ctr: 0.044, avg_position: 9.1 },
  ],
  top_pages: [
    {
      page_id: "pg-live-1",
      url: "https://example.ir/seo-guide",
      title: "راهنمای جامع سئو",
      clicks: 920,
      impressions: 15000,
      avg_ctr: 0.061,
      avg_position: 4.5,
    },
  ],
  top_queries: [
    {
      keyword_id: "kw-live-1",
      query: "آموزش سئو تکنیکال",
      clicks: 430,
      impressions: 7800,
      avg_ctr: 0.055,
      avg_position: 5.2,
    },
  ],
};

const SAMPLE_AI_COSTS: AiCostsReportDto = {
  tenant_id: "ten-1",
  date_from: "2026-11-08",
  date_to: "2026-12-08",
  total_requests: 95,
  total_tokens: 280000,
  total_cost_usd: 11.42,
  ai_cost_by_capability: [
    {
      capability: "article_generation",
      request_count: 50,
      total_tokens: 200000,
      total_cost_usd: 8.5,
    },
  ],
  ai_cost_by_provider: [
    {
      provider_name: "9Router",
      request_count: 95,
      total_tokens: 280000,
      total_cost_usd: 11.42,
      error_rate: 0.01,
      fallback_rate: 0.02,
    },
  ],
};

async function flushUi(cycles = 6) {
  for (let i = 0; i < cycles; i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 5));
    });
  }
}

describe("CP06-PR4 Overview & Reports UI", () => {
  const cleanups: Array<() => void> = [];

  beforeEach(() => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    if (!URL.createObjectURL) {
      Object.defineProperty(URL, "createObjectURL", {
        writable: true,
        value: vi.fn(() => "blob:mock-url"),
      });
    } else {
      vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mock-url");
    }
    if (!URL.revokeObjectURL) {
      Object.defineProperty(URL, "revokeObjectURL", {
        writable: true,
        value: vi.fn(),
      });
    } else {
      vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    }
  });

  afterEach(() => {
    while (cleanups.length > 0) {
      cleanups.pop()?.();
    }
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function renderApp(element: ReactNode, auth: AuthContextValue) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    act(() => {
      root.render(
        <QueryClientProvider client={qc}>
          <AuthContext.Provider value={auth}>{element}</AuthContext.Provider>
        </QueryClientProvider>,
      );
    });
    cleanups.push(() => {
      act(() => {
        root.unmount();
      });
      container.remove();
    });
    return { container };
  }

  it("renders live KPIs, projects, activity, and service health on authenticated OverviewPage without DemoBadge", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);
    const overviewSpy = vi
      .spyOn(icpeClient, "getOverviewReport")
      .mockResolvedValue(SAMPLE_OVERVIEW);

    const { container } = renderApp(<OverviewPage />, makeAuthValue("editor"));
    await flushUi();

    expect(overviewSpy).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[data-testid="live-kpi-grid"]')).not.toBeNull();
    expect(container.textContent).toContain("پروژه زنده راهنمای سئو");
    expect(container.textContent).toContain("سارا محمدی");
    expect(container.textContent).toContain("PostgreSQL");
    expect(container.textContent).toContain("اختلال جزئی");
    expect(container.textContent).not.toContain("داده نمایشی");
    expect(container.textContent).not.toContain("حالت نمایشی");
  });

  it("renders DemoBadge on OverviewPage and ReportsPage when isDemoModeAllowed() is true", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(true);
    const overviewSpy = vi.spyOn(icpeClient, "getOverviewReport");
    const prodSpy = vi.spyOn(icpeClient, "getProductionReport");

    const overviewRender = renderApp(<OverviewPage />, makeAuthValue("editor"));
    await flushUi();
    expect(overviewSpy).not.toHaveBeenCalled();
    expect(overviewRender.container.textContent).toContain("داده نمایشی");

    const reportsRender = renderApp(<ReportsPage />, makeAuthValue("editor"));
    await flushUi();
    expect(prodSpy).not.toHaveBeenCalled();
    expect(reportsRender.container.textContent).toContain("داده نمایشی");
  });

  it("renders production & search tabs on /reports and triggers CSV/JSON export", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([
      {
        siteId: "site-live-1",
        tenantId: "ten-1",
        name: "سایت اصلی",
        domain: "example.ir",
        status: "active",
        connections: {
          wordpress: "not_connected",
          rankmath: "not_connected",
          gsc: "not_connected",
        },
        lastSyncAt: "2026-12-01T00:00:00Z",
      },
    ]);
    const prodSpy = vi
      .spyOn(icpeClient, "getProductionReport")
      .mockResolvedValue(SAMPLE_PRODUCTION);
    const searchSpy = vi.spyOn(icpeClient, "getSearchReport").mockResolvedValue(SAMPLE_SEARCH);
    const exportSpy = vi.spyOn(icpeClient, "downloadReportExport").mockResolvedValue({
      blob: new Blob(["col1,col2\n1,2"], { type: "text/csv" }),
      filename: "production.csv",
      contentType: "text/csv",
    });
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    const { container } = renderApp(<ReportsPage />, makeAuthValue("editor"));
    await flushUi();

    expect(prodSpy).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[data-testid="production-report-tab"]')).not.toBeNull();

    const csvBtn = container.querySelector('[data-testid="export-csv-btn"]') as HTMLButtonElement;
    await act(async () => {
      csvBtn.click();
    });
    await flushUi();

    expect(exportSpy).toHaveBeenCalledWith(
      expect.objectContaining({ report_type: "production", format: "csv" }),
    );
    expect(clickSpy).toHaveBeenCalledTimes(1);

    const searchTab = container.querySelector('[data-testid="tab-search"]') as HTMLElement;
    await act(async () => {
      searchTab.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
      searchTab.click();
    });
    await flushUi();

    expect(searchSpy).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[data-testid="search-report-tab"]')).not.toBeNull();
    expect(container.textContent).toContain("آموزش سئو تکنیکال");
  });

  it.each(["editor", "viewer"] as const)(
    "hides and blocks AI-cost tab & export for %s role",
    async (role) => {
      vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
      vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);
      vi.spyOn(icpeClient, "listSites").mockResolvedValue([]);
      vi.spyOn(icpeClient, "getProductionReport").mockResolvedValue(SAMPLE_PRODUCTION);
      const aiCostsSpy = vi.spyOn(icpeClient, "getAiCostsReport");

      const { container } = renderApp(<ReportsPage />, makeAuthValue(role));
      await flushUi();

      expect(container.querySelector('[data-testid="tab-ai-costs"]')).toBeNull();
      expect(container.querySelector('[data-testid="ai-costs-report-tab"]')).toBeNull();
      expect(container.textContent).not.toContain("هزینه‌های هوش مصنوعی");
      expect(aiCostsSpy).not.toHaveBeenCalled();
    },
  );

  it.each(["owner", "admin"] as const)(
    "shows AI-cost tab and allows ai_cost export for %s role",
    async (role) => {
      vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
      vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);
      vi.spyOn(icpeClient, "listSites").mockResolvedValue([]);
      vi.spyOn(icpeClient, "getProductionReport").mockResolvedValue(SAMPLE_PRODUCTION);
      const aiCostsSpy = vi
        .spyOn(icpeClient, "getAiCostsReport")
        .mockResolvedValue(SAMPLE_AI_COSTS);
      const exportSpy = vi.spyOn(icpeClient, "downloadReportExport").mockResolvedValue({
        blob: new Blob(["{}"], { type: "application/json" }),
        filename: "ai-costs.json",
        contentType: "application/json",
      });
      vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

      const { container } = renderApp(<ReportsPage />, makeAuthValue(role));
      await flushUi();

      const aiTab = container.querySelector('[data-testid="tab-ai-costs"]') as HTMLElement;
      expect(aiTab).not.toBeNull();

      await act(async () => {
        aiTab.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
        aiTab.click();
      });
      await flushUi();

      expect(aiCostsSpy).toHaveBeenCalledTimes(1);
      expect(container.querySelector('[data-testid="ai-costs-report-tab"]')).not.toBeNull();
      expect(container.textContent).toContain("$11.42");

      const jsonBtn = container.querySelector(
        '[data-testid="export-json-btn"]',
      ) as HTMLButtonElement;
      await act(async () => {
        jsonBtn.click();
      });
      await flushUi();

      expect(exportSpy).toHaveBeenCalledWith(
        expect.objectContaining({ report_type: "ai_cost", format: "json" }),
      );
    },
  );
});
