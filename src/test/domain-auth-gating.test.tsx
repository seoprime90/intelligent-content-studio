import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AiProvidersPanel } from "@/features/ai-providers/AiProvidersPage";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { SiteProvider, useSites } from "@/features/keywords/SiteContext";
import { OverviewPage } from "@/features/overview/OverviewPage";
import * as hydratedModule from "@/hooks/use-hydrated";
import { icpeClient } from "@/lib/api/icpeClient";

function makeAuthValue(overrides: Partial<AuthContextValue> = {}): AuthContextValue {
  return {
    status: "unauthenticated",
    user: null,
    activeTenant: null,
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

function SiteProbe() {
  const { mode, sites, backendReachable } = useSites();
  return (
    <div>
      <span data-testid="site-mode">{mode}</span>
      <span data-testid="site-count">{sites.length}</span>
      <span data-testid="site-backend">{String(backendReachable)}</span>
    </div>
  );
}

describe("AUTH-07-T6 domain authentication & production demo gating", () => {
  const cleanups: Array<() => void> = [];

  afterEach(() => {
    while (cleanups.length > 0) {
      cleanups.pop()?.();
    }
    vi.restoreAllMocks();
  });

  function renderWithRoot(element: ReactNode) {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    act(() => {
      root.render(element);
    });
    const unmount = () => {
      act(() => {
        root.unmount();
      });
      container.remove();
    };
    cleanups.push(unmount);
    return { container, unmount };
  }

  it.each([
    { label: "unauthenticated", overrides: { status: "unauthenticated" as const } },
    { label: "loading", overrides: { status: "loading" as const } },
    {
      label: "mustChangePassword === true",
      overrides: { status: "authenticated" as const, mustChangePassword: true },
    },
  ])(
    "does not fire /health, /sites, or /ai/* requests when auth is $label",
    async ({ overrides }) => {
      vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
      const healthSpy = vi.spyOn(icpeClient, "health");
      const listSitesSpy = vi.spyOn(icpeClient, "listSites");
      const listAiProvidersSpy = vi.spyOn(icpeClient, "listAiProviders");
      const listAiProfilesSpy = vi.spyOn(icpeClient, "listAiTaskProfiles");
      const getAiUsageSpy = vi.spyOn(icpeClient, "getAiUsage");
      const listAiLogsSpy = vi.spyOn(icpeClient, "listAiLogs");
      const listAiAuditSpy = vi.spyOn(icpeClient, "listAiAuditLogs");

      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      renderWithRoot(
        <QueryClientProvider client={qc}>
          <AuthContext.Provider value={makeAuthValue(overrides)}>
            <SiteProvider>
              <SiteProbe />
            </SiteProvider>
            <AiProvidersPanel />
          </AuthContext.Provider>
        </QueryClientProvider>,
      );

      await act(async () => {
        await new Promise((r) => setTimeout(r, 25));
      });

      expect(healthSpy).not.toHaveBeenCalled();
      expect(listSitesSpy).not.toHaveBeenCalled();
      expect(listAiProvidersSpy).not.toHaveBeenCalled();
      expect(listAiProfilesSpy).not.toHaveBeenCalled();
      expect(getAiUsageSpy).not.toHaveBeenCalled();
      expect(listAiLogsSpy).not.toHaveBeenCalled();
      expect(listAiAuditSpy).not.toHaveBeenCalled();
    },
  );

  it("fires /health, /sites, and /ai/* requests once authenticated without mustChangePassword", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    const healthSpy = vi.spyOn(icpeClient, "health").mockResolvedValue({
      status: "ok",
      database: "ok",
      redis: "ok",
      nine_router_configured: false,
    });
    const listSitesSpy = vi.spyOn(icpeClient, "listSites").mockResolvedValue([]);
    const listAiProvidersSpy = vi.spyOn(icpeClient, "listAiProviders").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listAiTaskProfiles").mockResolvedValue([]);
    vi.spyOn(icpeClient, "getAiUsage").mockResolvedValue({
      days: 30,
      total_requests: 0,
      total_input_tokens: 0,
      total_output_tokens: 0,
      measured_cost_usd: 0,
      estimated_cost_usd: 0,
      by_provider: [],
    });
    vi.spyOn(icpeClient, "listAiLogs").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listAiAuditLogs").mockResolvedValue([]);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = renderWithRoot(
      <QueryClientProvider client={qc}>
        <AuthContext.Provider
          value={makeAuthValue({ status: "authenticated", mustChangePassword: false })}
        >
          <SiteProvider>
            <SiteProbe />
          </SiteProvider>
          <AiProvidersPanel />
        </AuthContext.Provider>
      </QueryClientProvider>,
    );

    await vi.waitFor(() => {
      expect(healthSpy).toHaveBeenCalled();
      expect(listSitesSpy).toHaveBeenCalled();
      expect(listAiProvidersSpy).toHaveBeenCalled();
    });

    expect(container.querySelector('[data-testid="site-backend"]')?.textContent).toBe("true");
  });

  it("never renders DemoBadge or DEMO_* data in SiteProvider, AiProvidersPanel, or OverviewPage when isDemoModeAllowed() is false", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = renderWithRoot(
      <QueryClientProvider client={qc}>
        <AuthContext.Provider value={makeAuthValue({ status: "unauthenticated" })}>
          <SiteProvider>
            <SiteProbe />
          </SiteProvider>
          <AiProvidersPanel />
          <OverviewPage />
        </AuthContext.Provider>
      </QueryClientProvider>,
    );

    await act(async () => {
      await new Promise((r) => setTimeout(r, 25));
    });

    expect(container.querySelector('[data-testid="site-mode"]')?.textContent).toBe("live");
    expect(container.querySelector('[data-testid="site-count"]')?.textContent).toBe("0");
    expect(container.textContent).not.toContain("حالت نمایشی");
    expect(container.textContent).not.toContain("پیش‌نمایش نمایشی");
    expect(container.textContent).not.toContain("داده نمایشی");
    expect(container.textContent).not.toContain("TypeSafe Jev");
    expect(container.textContent).not.toContain("کل پروژه‌های محتوا");
    expect(container.textContent).toContain("نمای کلی فضای کاری");
  });
});
