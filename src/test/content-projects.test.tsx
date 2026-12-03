import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { ProjectsPage } from "@/features/projects/ProjectsPage";
import * as hydratedModule from "@/hooks/use-hydrated";
import {
  icpeClient,
  type ContentBriefDto,
  type ContentProjectDetailDto,
} from "@/lib/api/icpeClient";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children, to, ...props }: { children: ReactNode; to?: string }) => (
    <a href={to ?? "#"} {...props}>
      {children}
    </a>
  ),
}));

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

function makeBrief(overrides: Partial<ContentBriefDto> = {}): ContentBriefDto {
  return {
    id: "brf-1",
    project_id: "proj-1",
    site_id: "site-live-1",
    tenant_id: "ten-1",
    version: 1,
    status: "draft",
    eligible_for_production: false,
    brief: {
      search_goal: "راهنمای خرید کفش کوهنوردی",
      search_intent: "commercial",
      target_audience: "کوهنوردان",
      language: "fa",
      suggested_title: "بهترین کفش کوهنوردی",
      seo_title: "بهترین کفش کوهنوردی | راهنمای ۱۴۰۵",
      meta_description: "مقایسه و راهنمای خرید کفش کوهنوردی.",
      outline: [{ level: "h2", heading: "انواع کفش کوهنوردی", notes: "" }],
      questions_to_answer: ["بهترین زیره چیست؟"],
      entities_and_terms: ["ویبرام", "گورتکس"],
      internal_link_candidates: [],
      sources_and_references: [],
      tone_and_style: "آموزشی و دقیق",
      suggested_word_count: 1500,
    },
    ai_provider_name: "9Router",
    ai_model_key: "gpt-4o-mini",
    ai_correlation_id: "corr-1",
    input_tokens: 300,
    output_tokens: 500,
    measured_cost_usd: 0.01,
    estimated_cost_usd: null,
    cost_basis: "measured",
    submitted_by: null,
    submitted_at: null,
    reviewed_by: null,
    reviewed_at: null,
    decision_note: null,
    created_at: "2026-12-02T10:00:00Z",
    updated_at: "2026-12-02T10:00:00Z",
    ...overrides,
  };
}

describe("CP-01 Content Projects & Briefs UI", () => {
  const cleanups: Array<() => void> = [];

  afterEach(() => {
    while (cleanups.length > 0) {
      cleanups.pop()?.();
    }
    vi.restoreAllMocks();
  });

  function renderProjects(element: ReactNode) {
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

  it("supports brief generation, editing, submission, and approval gating", async () => {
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
        lastSyncAt: "2026-12-01T10:00:00Z",
        connections: {
          wordpress: "demo_connected",
          gsc: "demo_connected",
          rankmath: "demo_connected",
        },
      },
    ]);

    let currentProject: ContentProjectDetailDto = {
      id: "proj-1",
      site_id: "site-live-1",
      tenant_id: "ten-1",
      title: "پروژه کفش کوهنوردی",
      slug: null,
      status: "draft",
      language: "fa",
      created_by: "editor@example.com",
      approved_brief_id: null,
      keywords: [{ id: "pk-1", keyword_id: "kw-1", keyword: "کفش کوهنوردی", role: "primary" }],
      latest_brief: null,
      briefs: [],
      created_at: "2026-12-02T10:00:00Z",
      updated_at: "2026-12-02T10:00:00Z",
    };

    vi.spyOn(icpeClient, "listProjects").mockImplementation(async () => [currentProject]);
    vi.spyOn(icpeClient, "getProject").mockImplementation(async () => currentProject);

    const generateSpy = vi.spyOn(icpeClient, "generateBrief").mockImplementation(async () => {
      const b = makeBrief();
      currentProject = {
        ...currentProject,
        status: "brief_generated",
        latest_brief: b,
        briefs: [b],
      };
      return b;
    });

    const updateSpy = vi
      .spyOn(icpeClient, "updateBrief")
      .mockImplementation(async (_p, _b, next) => {
        const v2 = makeBrief({ id: "brf-2", version: 2, brief: next });
        currentProject = {
          ...currentProject,
          latest_brief: v2,
          briefs: [v2, ...currentProject.briefs],
        };
        return v2;
      });

    const submitSpy = vi
      .spyOn(icpeClient, "submitBrief")
      .mockImplementation(async (_p, briefId) => {
        const submitted = makeBrief({
          id: briefId,
          version: 2,
          status: "pending_approval",
          submitted_by: "editor@example.com",
        });
        currentProject = {
          ...currentProject,
          status: "in_review",
          latest_brief: submitted,
          briefs: currentProject.briefs.map((b) => (b.id === briefId ? submitted : b)),
        };
        return submitted;
      });

    const decideSpy = vi
      .spyOn(icpeClient, "decideBrief")
      .mockImplementation(async (_p, briefId) => {
        const approved = makeBrief({
          id: briefId,
          version: 2,
          status: "approved",
          eligible_for_production: true,
          reviewed_by: "editor@example.com",
        });
        currentProject = {
          ...currentProject,
          status: "approved",
          approved_brief_id: approved.id,
          latest_brief: approved,
          briefs: currentProject.briefs.map((b) => (b.id === briefId ? approved : b)),
        };
        return approved;
      });

    const { container } = renderProjects(<ProjectsPage />);
    await flushUi(10);

    expect(container.textContent).toContain("پروژه کفش کوهنوردی");
    expect(container.textContent).toContain("کفش کوهنوردی (اصلی)");
    expect(container.textContent).not.toContain("آماده برای تولید محتوا (CP-02)");

    // Generate brief
    const genBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تولید بریف با هوش مصنوعی"),
    );
    expect(genBtn).toBeDefined();
    await act(async () => {
      genBtn!.click();
    });
    await flushUi(8);
    expect(generateSpy).toHaveBeenCalledWith("proj-1");
    expect(container.textContent).toContain("بریف محتوا (نسخه ۱)");
    expect(container.textContent).not.toContain("آماده برای تولید محتوا (CP-02)");

    // Edit & save
    const saveBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("ذخیره ویرایش‌ها"),
    );
    await act(async () => {
      saveBtn!.click();
    });
    await flushUi(8);
    expect(updateSpy).toHaveBeenCalled();

    // Submit for approval
    const submitBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("ارسال برای تأیید"),
    );
    await act(async () => {
      submitBtn!.click();
    });
    await flushUi(8);
    expect(submitSpy).toHaveBeenCalled();

    // Approve brief
    const approveBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تأیید بریف"),
    );
    expect(approveBtn).toBeDefined();
    await act(async () => {
      approveBtn!.click();
    });
    await flushUi(8);
    expect(decideSpy).toHaveBeenCalledWith("proj-1", "brf-2", "approved", undefined);
    expect(container.textContent).toContain("آماده برای تولید محتوا (CP-02)");
    expect(container.querySelector('[aria-label="انتخاب نسخه بریف"]')).not.toBeNull();
  });

  it("shows explicit offline state when FastAPI is unavailable", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(true);
    vi.spyOn(icpeClient, "health").mockRejectedValue(new Error("offline"));

    const { container } = renderProjects(<ProjectsPage />);
    await flushUi(10);

    expect(container.textContent).toContain("اتصال زنده به بک‌اند برقرار نیست");
  });
});
