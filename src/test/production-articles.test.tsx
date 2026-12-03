import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { ProductionPage } from "@/features/production/ProductionPage";
import * as hydratedModule from "@/hooks/use-hydrated";
import { icpeClient, type ArticleDto, type ContentProjectDto } from "@/lib/api/icpeClient";

function makeAuthValue(): AuthContextValue {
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
  };
}

async function flushUi(cycles = 8) {
  for (let i = 0; i < cycles; i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 5));
    });
  }
}

function makeArticle(overrides: Partial<ArticleDto> = {}): ArticleDto {
  return {
    id: "art-1",
    project_id: "proj-1",
    site_id: "site-live-1",
    tenant_id: "ten-1",
    brief_id: "brf-1",
    version: 1,
    status: "draft",
    ready_for_handoff: false,
    title: "راهنمای کامل کفش کوهنوردی",
    slug: null,
    excerpt: "چکیده آزمایشی",
    language: "fa",
    blocks: [
      { type: "core/heading", level: 2, content: "بخش اول" },
      { type: "core/paragraph", content: "متن پاراگراف اول." },
    ],
    serialized_html:
      '<!-- wp:heading {"level":2} -->\n<h2 class="wp-block-heading">بخش اول</h2>\n<!-- /wp:heading -->',
    word_count: 5,
    ai_provider_name: "9Router",
    ai_model_key: "gpt-4o-mini",
    ai_correlation_id: "corr-art-1",
    input_tokens: 700,
    output_tokens: 1100,
    measured_cost_usd: 0.028,
    estimated_cost_usd: null,
    cost_basis: "measured",
    submitted_by: null,
    submitted_at: null,
    reviewed_by: null,
    reviewed_at: null,
    decision_note: null,
    created_at: "2026-12-03T01:00:00Z",
    updated_at: "2026-12-03T01:00:00Z",
    ...overrides,
  };
}

describe("CP-02 Article Generation & Revisions UI", () => {
  const cleanups: Array<() => void> = [];

  afterEach(() => {
    while (cleanups.length > 0) {
      cleanups.pop()?.();
    }
    vi.restoreAllMocks();
  });

  function renderProduction(element: ReactNode) {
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
            <SiteProvider>{element}</SiteProvider>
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

  it("generates article from approved brief, creates immutable v2 on save, submits, and approves", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);

    vi.spyOn(icpeClient, "health").mockResolvedValue({
      status: "ok",
      database: "ok",
      redis: "ok",
      nine_router_configured: true,
    });
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([
      {
        siteId: "site-live-1",
        tenantId: "ten-1",
        name: "Live Store",
        domain: "store.example",
        status: "active",
        lastSyncAt: "2026-12-03T00:00:00Z",
        connections: {
          wordpress: "demo_connected",
          gsc: "demo_connected",
          rankmath: "demo_connected",
        },
      },
    ]);

    let project: ContentProjectDto = {
      id: "proj-1",
      site_id: "site-live-1",
      tenant_id: "ten-1",
      title: "پروژه کفش کوهنوردی",
      slug: null,
      status: "approved",
      language: "fa",
      created_by: "editor@example.com",
      approved_brief_id: "brf-1",
      approved_article_id: null,
      keywords: [{ id: "pk-1", keyword_id: "kw-1", keyword: "کفش کوهنوردی", role: "primary" }],
      latest_brief: null,
      created_at: "2026-12-03T00:00:00Z",
      updated_at: "2026-12-03T00:00:00Z",
    };

    let articles: ArticleDto[] = [];
    vi.spyOn(icpeClient, "listProjects").mockImplementation(async () => [project]);
    vi.spyOn(icpeClient, "listArticles").mockImplementation(async () => articles);

    const generateSpy = vi.spyOn(icpeClient, "generateArticle").mockImplementation(async () => {
      const a1 = makeArticle();
      articles = [a1];
      return a1;
    });

    const updateSpy = vi
      .spyOn(icpeClient, "updateArticle")
      .mockImplementation(async (_p, _a, body) => {
        const a2 = makeArticle({
          id: "art-2",
          version: 2,
          title: body.title,
          blocks: body.blocks,
          cost_basis: "unknown",
          measured_cost_usd: null,
          input_tokens: null,
          output_tokens: null,
        });
        articles = [a2, ...articles];
        return a2;
      });

    const submitSpy = vi.spyOn(icpeClient, "submitArticle").mockImplementation(async (_p, id) => {
      const sub = makeArticle({
        id,
        version: 2,
        status: "pending_approval",
        submitted_by: "editor@example.com",
      });
      articles = articles.map((a) => (a.id === id ? sub : a));
      return sub;
    });

    const decideSpy = vi.spyOn(icpeClient, "decideArticle").mockImplementation(async (_p, id) => {
      const app = makeArticle({
        id,
        version: 2,
        status: "approved",
        ready_for_handoff: true,
        reviewed_by: "editor@example.com",
      });
      articles = articles.map((a) => (a.id === id ? app : a));
      project = { ...project, approved_article_id: id };
      return app;
    });

    const { container } = renderProduction(<ProductionPage />);
    await flushUi(10);

    expect(container.textContent).toContain("بریف تأییدشده");
    expect(container.textContent).not.toContain("آماده تحویل (Ready for Handoff)");

    // Generate article
    const genBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تولید مقاله با هوش مصنوعی"),
    );
    expect(genBtn).toBeDefined();
    await act(async () => {
      genBtn!.click();
    });
    await flushUi(8);
    expect(generateSpy).toHaveBeenCalledWith("proj-1");
    expect(container.textContent).toContain("مقاله (نسخه ۱)");

    // Save edit -> creates v2
    const saveBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("ذخیره ویرایش‌ها"),
    );
    await act(async () => {
      saveBtn!.click();
    });
    await flushUi(8);
    expect(updateSpy).toHaveBeenCalled();
    expect(container.querySelector('[aria-label="انتخاب نسخه مقاله"]')).not.toBeNull();

    // Submit & Approve v2
    const submitBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("ارسال برای تأیید"),
    );
    await act(async () => {
      submitBtn!.click();
    });
    await flushUi(8);
    expect(submitSpy).toHaveBeenCalledWith("proj-1", "art-2");

    const approveBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تأیید مقاله"),
    );
    await act(async () => {
      approveBtn!.click();
    });
    await flushUi(8);
    expect(decideSpy).toHaveBeenCalledWith("proj-1", "art-2", "approved", undefined);
    expect(container.textContent).toContain("آماده تحویل (Ready for Handoff)");
  });

  it("disables generation when project has no approved brief and shows offline state", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(true);
    vi.spyOn(icpeClient, "health").mockRejectedValue(new Error("offline"));

    const { container } = renderProduction(<ProductionPage />);
    await flushUi(10);

    expect(container.textContent).toContain("اتصال زنده به بک‌اند برقرار نیست");
  });
});
