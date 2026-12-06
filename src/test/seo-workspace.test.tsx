import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { SeoEnrichmentPage } from "@/features/seo/SeoEnrichmentPage";
import * as hydratedModule from "@/hooks/use-hydrated";
import {
  IcpeApiError,
  icpeClient,
  type ArticleDto,
  type ArticleSeoEnrichmentDto,
  type ContentProjectDto,
  type TrustedExternalSourceDto,
} from "@/lib/api/icpeClient";

function makeAuthValue(role: "owner" | "admin" | "editor" | "viewer" = "editor"): AuthContextValue {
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
  };
}

async function flushUi(cycles = 8) {
  for (let i = 0; i < cycles; i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 5));
    });
  }
}

function makeProject(overrides: Partial<ContentProjectDto> = {}): ContentProjectDto {
  return {
    id: "proj-1",
    site_id: "site-live-1",
    tenant_id: "ten-1",
    title: "پروژه کفش کوهنوردی",
    slug: "hiking-shoes",
    status: "approved",
    language: "fa",
    created_by: "editor@example.com",
    approved_brief_id: "brf-1",
    approved_article_id: "art-1",
    approved_seo_enrichment_id: null,
    keywords: [],
    latest_brief: null,
    created_at: "2026-12-06T00:00:00Z",
    updated_at: "2026-12-06T00:00:00Z",
    ...overrides,
  };
}

function makeApprovedArticle(overrides: Partial<ArticleDto> = {}): ArticleDto {
  return {
    id: "art-1",
    project_id: "proj-1",
    site_id: "site-live-1",
    tenant_id: "ten-1",
    brief_id: "brf-1",
    version: 1,
    status: "approved",
    ready_for_handoff: true,
    title: "راهنمای کامل خرید کفش کوهنوردی",
    slug: "راهنمای-خرید-کفش-کوهنوردی",
    excerpt: "چکیده آزمایشی",
    language: "fa",
    blocks: [{ type: "core/paragraph", content: "متن مقاله." }],
    serialized_html: "",
    word_count: 20,
    ai_provider_name: "9Router",
    ai_model_key: "gpt-4o-mini",
    ai_correlation_id: "corr-art-1",
    input_tokens: 500,
    output_tokens: 900,
    measured_cost_usd: 0.02,
    estimated_cost_usd: null,
    cost_basis: "measured",
    submitted_by: "editor@example.com",
    submitted_at: "2026-12-06T00:00:00Z",
    reviewed_by: "editor@example.com",
    reviewed_at: "2026-12-06T00:00:00Z",
    decision_note: null,
    created_at: "2026-12-06T00:00:00Z",
    updated_at: "2026-12-06T00:00:00Z",
    ...overrides,
  };
}

function makeSeo(overrides: Partial<ArticleSeoEnrichmentDto> = {}): ArticleSeoEnrichmentDto {
  return {
    id: "seo-1",
    project_id: "proj-1",
    site_id: "site-live-1",
    tenant_id: "ten-1",
    article_id: "art-1",
    version: 1,
    status: "draft",
    ready_for_handoff: false,
    seo_title: "راهنمای جامع خرید کفش کوهنوردی حرفه‌ای",
    meta_description:
      "در این راهنمای جامع نکات انتخاب کفش کوهنوردی و زیره ویبرام را بررسی می‌کنیم.",
    slug: "راهنمای-خرید-کفش-کوهنوردی",
    canonical_url: null,
    robots: { index: true, follow: true },
    focus_keyword: "کفش کوهنوردی",
    secondary_keywords: ["زیره ویبرام"],
    internal_links: [
      {
        target_page_id: "pg-1",
        target_url: "https://shop.example.com/vibram",
        target_title: "بررسی زیره ویبرام",
        anchor_text: "زیره ویبرام",
        origin: "deterministic",
        approval_status: "auto_approved",
        matched_keyword: "زیره ویبرام",
      },
      {
        target_page_id: "pg-2",
        target_url: "https://shop.example.com/backpack",
        target_title: "راهنمای کوله پشتی",
        anchor_text: "کوله پشتی کوهنوردی",
        origin: "ai_suggested",
        approval_status: "pending",
        matched_keyword: null,
      },
    ],
    external_links: [
      {
        url: "https://who.int/safety",
        domain: "who.int",
        anchor_text: "ایمنی کوهستان",
        title: "WHO Safety",
        origin: "ai_suggested",
        is_trusted_source: true,
        approval_status: "pending",
      },
    ],
    structured_data: { "@context": "https://schema.org", "@graph": [{ "@type": "Article" }] },
    rank_math_payload: { rank_math_focus_keyword: "کفش کوهنوردی, زیره ویبرام" },
    seo_score: 90,
    validation_results: [
      {
        code: "link_approvals_complete",
        label: "بررسی انسانی لینک‌ها",
        status: "fail",
        score_awarded: 0,
        max_score: 10,
        message: "۲ لینک پیشنهادی هنوز در انتظار تأیید یا رد ویراستار است.",
      },
    ],
    validation_passed: false,
    ai_provider_name: "9Router",
    ai_model_key: "gpt-4o-mini",
    ai_correlation_id: "corr-seo-1",
    input_tokens: 300,
    output_tokens: 140,
    measured_cost_usd: 0.012,
    estimated_cost_usd: null,
    cost_basis: "measured",
    submitted_by: null,
    submitted_at: null,
    reviewed_by: null,
    reviewed_at: null,
    decision_note: null,
    created_at: "2026-12-06T01:00:00Z",
    updated_at: "2026-12-06T01:00:00Z",
    ...overrides,
  };
}

function renderWithProviders(
  ui: ReactNode,
  role: "owner" | "admin" | "editor" | "viewer" = "editor",
) {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const root = createRoot(container);
  act(() => {
    root.render(
      <AuthContext.Provider value={makeAuthValue(role)}>
        <QueryClientProvider client={queryClient}>
          <SiteProvider>{ui}</SiteProvider>
        </QueryClientProvider>
      </AuthContext.Provider>,
    );
  });
  return { container, root };
}

function setupLiveMocks(opts: {
  articles?: ArticleDto[];
  enrichments?: ArticleSeoEnrichmentDto[];
  sources?: TrustedExternalSourceDto[];
}) {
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
      name: "سایت کوهستان",
      domain: "shop.example.com",
      status: "active",
      lastSyncAt: "2026-12-06T00:00:00Z",
      connections: {
        wordpress: "demo_connected",
        rankmath: "demo_connected",
        gsc: "demo_connected",
      },
    },
  ]);
  vi.spyOn(icpeClient, "listProjects").mockResolvedValue([makeProject()]);
  vi.spyOn(icpeClient, "listArticles").mockResolvedValue(opts.articles ?? [makeApprovedArticle()]);
  vi.spyOn(icpeClient, "listSeoEnrichments").mockResolvedValue(opts.enrichments ?? []);
  vi.spyOn(icpeClient, "listTrustedSources").mockResolvedValue(
    opts.sources ?? [
      {
        id: "tes-1",
        tenant_id: "ten-1",
        site_id: "site-live-1",
        domain: "who.int",
        label: "WHO",
        category: "health",
        language: "en",
        is_active: true,
        created_at: "2026-12-06T00:00:00Z",
        updated_at: "2026-12-06T00:00:00Z",
      },
    ],
  );
}

describe("CP-03 Frontend SEO Workspace", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("shows empty state when project has no approved article", async () => {
    setupLiveMocks({
      articles: [makeApprovedArticle({ status: "draft", ready_for_handoff: false })],
    });
    const { container, root } = renderWithProviders(<SeoEnrichmentPage />);
    await flushUi();

    expect(container.textContent).toContain("این پروژه هنوز مقاله تأییدشده ندارد");
    expect(container.textContent).toContain("رفتن به تولید محتوا");
    act(() => root.unmount());
  });

  it("generates SEO enrichment, approves links, edits revision, and submits/approves", async () => {
    const v1 = makeSeo();
    const v2 = makeSeo({
      id: "seo-2",
      version: 2,
      seo_score: 100,
      validation_passed: true,
      internal_links: v1.internal_links.map((l) => ({ ...l, approval_status: "approved" })),
      external_links: v1.external_links.map((l) => ({ ...l, approval_status: "approved" })),
      validation_results: [
        {
          code: "link_approvals_complete",
          label: "بررسی انسانی لینک‌ها",
          status: "pass",
          score_awarded: 10,
          max_score: 10,
          message: "تمامی لینک‌ها بررسی شده‌اند.",
        },
      ],
    });
    const v2Pending = { ...v2, status: "pending_approval" as const };
    const v2Approved = {
      ...v2,
      status: "approved" as const,
      ready_for_handoff: true,
      reviewed_by: "editor@example.com",
    };

    const currentList: ArticleSeoEnrichmentDto[] = [];
    setupLiveMocks({ enrichments: currentList });
    vi.spyOn(icpeClient, "listSeoEnrichments").mockImplementation(async () => [...currentList]);
    const genSpy = vi.spyOn(icpeClient, "generateSeoEnrichment").mockImplementation(async () => {
      currentList.unshift(v1);
      return v1;
    });
    const decideLinksSpy = vi.spyOn(icpeClient, "decideSeoLinks").mockImplementation(async () => {
      currentList.unshift(v2);
      return v2;
    });
    const submitSpy = vi.spyOn(icpeClient, "submitSeoEnrichment").mockImplementation(async () => {
      currentList[0] = v2Pending;
      return v2Pending;
    });
    const decideSpy = vi.spyOn(icpeClient, "decideSeoEnrichment").mockImplementation(async () => {
      currentList[0] = v2Approved;
      return v2Approved;
    });

    const { container, root } = renderWithProviders(<SeoEnrichmentPage />);
    await flushUi();

    const genBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تولید سئو با هوش مصنوعی"),
    );
    expect(genBtn).toBeTruthy();
    await act(async () => {
      genBtn!.click();
    });
    await flushUi();
    expect(genSpy).toHaveBeenCalledWith("proj-1", "art-1", {
      include_ai_links: true,
      custom_focus_keyword: null,
    });
    expect(container.textContent).toContain("پیش‌نمایش نتیجه گوگل");
    expect(container.textContent).toContain("کوله پشتی کوهنوردی");
    expect(container.textContent).toContain("دامنه معتبر");

    // Approve pending internal link -> v2 becomes validated
    const approveLinkBtns = Array.from(container.querySelectorAll("button")).filter(
      (b) => b.textContent?.trim() === "تأیید",
    );
    expect(approveLinkBtns.length).toBeGreaterThan(0);
    await act(async () => {
      approveLinkBtns[0]?.click();
    });
    await flushUi();
    expect(decideLinksSpy).toHaveBeenCalledTimes(1);

    // Submit for approval & final approve
    const submitBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("ارسال برای تأیید"),
    );
    expect(submitBtn?.disabled).toBe(false);
    await act(async () => {
      submitBtn!.click();
    });
    await flushUi();
    expect(submitSpy).toHaveBeenCalledWith("proj-1", "art-1", "seo-2");

    const finalApproveBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تأیید نهایی"),
    );
    expect(finalApproveBtn).toBeTruthy();
    await act(async () => {
      finalApproveBtn!.click();
    });
    await flushUi();
    expect(decideSpy).toHaveBeenCalledWith("proj-1", "art-1", "seo-2", "approved", undefined);
    expect(container.textContent).toContain("آماده تحویل انتشار");

    act(() => root.unmount());
  });

  it("hides mutation controls for viewer role and surfaces API errors", async () => {
    const v1 = makeSeo();
    setupLiveMocks({ enrichments: [v1] });
    vi.spyOn(icpeClient, "validateSeoEnrichment").mockRejectedValue(
      new Error("خطای اعتبارسنجی سرور"),
    );

    const { container, root } = renderWithProviders(<SeoEnrichmentPage />, "viewer");
    await flushUi();

    expect(container.textContent).not.toContain("تولید سئو با هوش مصنوعی");
    expect(container.textContent).not.toContain("ذخیره به عنوان نسخه جدید");
    expect(container.textContent).not.toContain("ارسال برای تأیید");

    const validateBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("اعتبارسنجی مجدد"),
    );
    expect(validateBtn).toBeTruthy();
    await act(async () => {
      validateBtn!.click();
    });
    await flushUi();
    expect(container.querySelector('[role="alert"]')?.textContent).toContain(
      "خطای اعتبارسنجی سرور",
    );

    act(() => root.unmount());
  });

  it("does not display connected state when backend health fails", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);
    vi.spyOn(icpeClient, "health").mockRejectedValue(new Error("ECONNREFUSED"));

    const { container, root } = renderWithProviders(<SeoEnrichmentPage />);
    await flushUi();

    expect(container.textContent).not.toContain("متصل به FastAPI");
    expect(container.textContent).toContain("بک‌اند در دسترس نیست");
    expect(container.textContent).toContain("اتصال زنده به بک‌اند برقرار نیست");

    act(() => root.unmount());
  });

  it("does not present generic 500 API failures as not-found or empty approved articles", async () => {
    setupLiveMocks({});
    vi.spyOn(icpeClient, "listArticles").mockRejectedValue(
      new IcpeApiError(500, "Internal Server Error"),
    );

    const { container, root } = renderWithProviders(<SeoEnrichmentPage />);
    await flushUi();

    expect(container.textContent).toContain("خطا در ارتباط با سرور");
    expect(container.textContent).toContain("تلاش مجدد");
    expect(container.textContent).not.toContain("این پروژه هنوز مقاله تأییدشده ندارد");
    expect(container.textContent).not.toContain("یافت نشد");

    act(() => root.unmount());
  });

  it("blocks submission when SEO form is dirty and submits newly saved revision", async () => {
    const v1 = makeSeo({
      id: "seo-1",
      version: 1,
      validation_passed: true,
      internal_links: [],
      external_links: [],
      validation_results: [],
    });
    const v2 = makeSeo({
      id: "seo-2",
      version: 2,
      seo_title: "عنوان سئو ویرایش‌شده و بهینه",
      validation_passed: true,
      internal_links: [],
      external_links: [],
      validation_results: [],
    });
    const v2Pending = { ...v2, status: "pending_approval" as const };

    const list: ArticleSeoEnrichmentDto[] = [v1];
    setupLiveMocks({ enrichments: list });
    vi.spyOn(icpeClient, "listSeoEnrichments").mockImplementation(async () => [...list]);
    const updateSpy = vi.spyOn(icpeClient, "updateSeoEnrichment").mockImplementation(async () => {
      list.unshift(v2);
      return v2;
    });
    const submitSpy = vi.spyOn(icpeClient, "submitSeoEnrichment").mockImplementation(async () => {
      list[0] = v2Pending;
      return v2Pending;
    });

    const { container, root } = renderWithProviders(<SeoEnrichmentPage />);
    await flushUi();

    const getSubmitBtn = () =>
      Array.from(container.querySelectorAll("button")).find((b) =>
        b.textContent?.includes("ارسال برای تأیید"),
      );

    // Initially clean & valid -> submit enabled
    expect(getSubmitBtn()?.disabled).toBe(false);

    // Edit SEO title -> form becomes dirty -> submit disabled
    const titleInput = container.querySelector<HTMLInputElement>("#seo-title-input");
    expect(titleInput).toBeTruthy();
    const nativeSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
    await act(async () => {
      nativeSetter?.call(titleInput, "عنوان سئو ویرایش‌شده و بهینه");
      titleInput!.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await flushUi();

    expect(container.textContent).toContain("تغییرات ذخیره‌نشده وجود دارد");
    expect(getSubmitBtn()?.disabled).toBe(true);

    // Save changes -> creates v2, clears dirty state, enables submit
    const saveBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("ذخیره به عنوان نسخه جدید"),
    );
    expect(saveBtn).toBeTruthy();
    await act(async () => {
      saveBtn!.click();
    });
    await flushUi();
    expect(updateSpy).toHaveBeenCalledTimes(1);
    expect(container.textContent).not.toContain("تغییرات ذخیره‌نشده وجود دارد");
    expect(getSubmitBtn()?.disabled).toBe(false);

    // Submitting now targets the newly saved revision (seo-2)
    await act(async () => {
      getSubmitBtn()!.click();
    });
    await flushUi();
    expect(submitSpy).toHaveBeenCalledWith("proj-1", "art-1", "seo-2");

    act(() => root.unmount());
  });
});
