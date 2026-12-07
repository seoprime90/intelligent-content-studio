import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import { WordPressCapabilitiesDialog } from "@/features/wordpress/WordPressCapabilitiesDialog";
import { WordPressPublishPanel } from "@/features/wordpress/WordPressPublishPanel";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { SeoEnrichmentPage } from "@/features/seo/SeoEnrichmentPage";
import * as hydratedModule from "@/hooks/use-hydrated";
import {
  IcpeApiError,
  icpeClient,
  type ArticleDto,
  type ContentProjectDto,
  type WordPressCapabilityDto,
  type WordPressPostMappingDto,
  type WordPressPreflightReportDto,
  type WordPressSyncJobDto,
} from "@/lib/api/icpeClient";
import type { Site } from "@/types/domain";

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

function makeJob(overrides: Partial<WordPressSyncJobDto> = {}): WordPressSyncJobDto {
  return {
    id: "wpj-1",
    tenant_id: "ten-1",
    site_id: "site-1",
    project_id: "proj-1",
    article_id: "art-1",
    article_version: 1,
    seo_enrichment_id: "seo-1",
    seo_version: 1,
    idempotency_key: "key-1",
    job_type: "create_draft",
    requested_status: "draft",
    status: "completed",
    worker_id: "worker-1",
    fencing_token: 1,
    lease_expires_at: null,
    attempt_count: 1,
    max_attempts: 4,
    next_retry_at: null,
    approved_by: "editor@example.com",
    approved_at: "2026-12-06T12:00:00Z",
    wp_post_id: "777",
    error_code: null,
    error_message: null,
    started_at: "2026-12-06T12:00:01Z",
    completed_at: "2026-12-06T12:00:05Z",
    created_at: "2026-12-06T12:00:00Z",
    updated_at: "2026-12-06T12:00:05Z",
    events: [
      {
        id: "ev-1",
        tenant_id: "ten-1",
        job_id: "wpj-1",
        step: "draft_created",
        status: "ok",
        details_json: { wp_post_id: "777" },
        created_at: "2026-12-06T12:00:03Z",
      },
    ],
    ...overrides,
  };
}

describe("CP04-PR5 WordPress Publish & Capabilities UI", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  function mount(ui: ReactNode, role: "owner" | "admin" | "editor" | "viewer" = "editor") {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    act(() => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <AuthContext.Provider value={makeAuthValue(role)}>{ui}</AuthContext.Provider>
        </QueryClientProvider>,
      );
    });
    return {
      host,
      unmount: () =>
        act(() => {
          root.unmount();
        }),
    };
  }

  it("runs preflight, enforces draft-only checkbox, and enqueues create_draft", async () => {
    vi.spyOn(icpeClient, "getWordPressMapping").mockRejectedValue(
      new IcpeApiError(404, "Not found"),
    );
    vi.spyOn(icpeClient, "listSiteWordPressJobs").mockResolvedValue([]);
    const preflightSpy = vi.spyOn(icpeClient, "runWordPressPreflight").mockResolvedValue({
      ok: true,
      project_id: "proj-1",
      site_id: "site-1",
      tenant_id: "ten-1",
      article_id: "art-1",
      article_version: 1,
      seo_enrichment_id: "seo-1",
      seo_version: 1,
      language: "fa",
      block_count: 3,
      word_count: 420,
      serialized_html_preview: "<!-- wp:paragraph --><p>سلام</p><!-- /wp:paragraph -->",
      blocking_errors: [],
      warnings: [],
    } satisfies WordPressPreflightReportDto);
    const createSpy = vi
      .spyOn(icpeClient, "createWordPressDraft")
      .mockResolvedValue(makeJob({ status: "queued", wp_post_id: null, events: [] }));
    vi.spyOn(icpeClient, "getWordPressJob").mockResolvedValue(
      makeJob({ status: "queued", wp_post_id: null, events: [] }),
    );

    const { host, unmount } = mount(<WordPressPublishPanel projectId="proj-1" siteId="site-1" />);
    await flushUi();

    const preflightBtn = Array.from(host.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Preflight"),
    );
    expect(preflightBtn).toBeTruthy();
    await act(async () => {
      preflightBtn!.click();
    });
    await flushUi();
    expect(preflightSpy).toHaveBeenCalledWith("proj-1");
    expect(host.textContent).toContain("Preflight تأیید شد");

    const createBtn = Array.from(host.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("ایجاد پیش‌نویس در وردپرس"),
    ) as HTMLButtonElement;
    expect(createBtn.disabled).toBe(true);

    const checkbox = host.querySelector("#wp-confirm-draft-only") as HTMLButtonElement;
    await act(async () => {
      checkbox.click();
    });
    await flushUi();
    expect(createBtn.disabled).toBe(false);

    await act(async () => {
      createBtn.click();
    });
    await flushUi();
    expect(createSpy).toHaveBeenCalledWith("proj-1", true);

    unmount();
  });

  it("renders partial_seo_failed recovery and triggers SEO-only retry without duplicate draft", async () => {
    const mapping: WordPressPostMappingDto = {
      id: "wpm-1",
      tenant_id: "ten-1",
      site_id: "site-1",
      project_id: "proj-1",
      article_id: "art-1",
      article_version: 1,
      seo_enrichment_id: "seo-1",
      seo_version: 1,
      wp_post_id: "777",
      wp_post_type: "post",
      requested_status: "draft",
      remote_status: "draft",
      remote_modified_gmt: "2026-12-06T12:00:00",
      wp_edit_url: "https://wp.example/wp-admin/post.php?post=777&action=edit",
      wp_preview_url: "https://wp.example/?p=777&preview=true",
      sync_status: "partial_seo_failed",
      seo_sync_error: "register_post_meta missing",
      last_synced_at: "2026-12-06T12:00:05Z",
      created_at: "2026-12-06T12:00:00Z",
      updated_at: "2026-12-06T12:00:05Z",
    };
    const partialJob = makeJob({
      status: "partial_failure",
      error_code: "rankmath_meta_unwritable",
      error_message: "register_post_meta missing",
    });

    vi.spyOn(icpeClient, "getWordPressMapping").mockResolvedValue(mapping);
    vi.spyOn(icpeClient, "listSiteWordPressJobs").mockResolvedValue([partialJob]);
    vi.spyOn(icpeClient, "getWordPressJob").mockResolvedValue(partialJob);
    const retrySpy = vi
      .spyOn(icpeClient, "retryWordPressJob")
      .mockResolvedValue(makeJob({ status: "queued", job_type: "retry_seo_sync" }));
    const syncSeoSpy = vi
      .spyOn(icpeClient, "syncWordPressSeo")
      .mockResolvedValue(makeJob({ status: "queued", job_type: "retry_seo_sync" }));

    const { host, unmount } = mount(<WordPressPublishPanel projectId="proj-1" siteId="site-1" />);
    await flushUi();

    expect(host.textContent).toContain("WP Post #777");
    expect(host.textContent).toContain("همگام‌سازی متای Rank Math کامل نشد");
    expect(host.textContent).toContain("draft_created");

    const syncSeoBtn = Array.from(host.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("همگام‌سازی مجدد سئو (Rank Math)"),
    ) as HTMLButtonElement;
    const retryBtn = Array.from(host.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تلاش مجدد همگام‌سازی سئو"),
    ) as HTMLButtonElement;
    expect(syncSeoBtn).toBeTruthy();
    expect(retryBtn).toBeTruthy();
    expect(syncSeoBtn.disabled).toBe(true);
    expect(retryBtn.disabled).toBe(true);

    // Clicking before confirmation must not call the API
    await act(async () => {
      syncSeoBtn.click();
      retryBtn.click();
    });
    await flushUi();
    expect(syncSeoSpy).not.toHaveBeenCalled();
    expect(retrySpy).not.toHaveBeenCalled();

    // Confirm draft-only checkbox -> both actions become enabled
    const checkbox = host.querySelector("#wp-confirm-draft-only") as HTMLButtonElement;
    await act(async () => {
      checkbox.click();
    });
    await flushUi();
    expect(syncSeoBtn.disabled).toBe(false);
    expect(retryBtn.disabled).toBe(false);

    await act(async () => {
      syncSeoBtn.click();
    });
    await flushUi();
    expect(syncSeoSpy).toHaveBeenCalledWith("proj-1");

    await act(async () => {
      retryBtn.click();
    });
    await flushUi();
    expect(retrySpy).toHaveBeenCalledWith("wpj-1");

    unmount();
  });

  it("renders requires_attention recovery actions and calls resolveWordPressJob", async () => {
    const attentionJob = makeJob({
      status: "requires_attention",
      wp_post_id: null,
      error_code: "first_write_ambiguous",
      error_message: "First write timed out",
    });

    vi.spyOn(icpeClient, "getWordPressMapping").mockRejectedValue(
      new IcpeApiError(404, "Not found"),
    );
    vi.spyOn(icpeClient, "listSiteWordPressJobs").mockResolvedValue([attentionJob]);
    vi.spyOn(icpeClient, "getWordPressJob").mockResolvedValue(attentionJob);
    const resolveSpy = vi
      .spyOn(icpeClient, "resolveWordPressJob")
      .mockResolvedValue(makeJob({ status: "queued" }));

    const { host, unmount } = mount(<WordPressPublishPanel projectId="proj-1" siteId="site-1" />);
    await flushUi();

    expect(host.textContent).toContain("نیازمند بررسی دستی");
    const confirmNoDraftBtn = Array.from(host.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تأیید نبود پیش‌نویس در وردپرس"),
    );
    expect(confirmNoDraftBtn).toBeTruthy();
    await act(async () => {
      confirmNoDraftBtn!.click();
    });
    await flushUi();
    expect(resolveSpy).toHaveBeenCalledWith("wpj-1", { action: "confirm_no_remote_draft" });

    unmount();
  });

  it("displays advertised vs verified WordPress and Rank Math capabilities in dialog", async () => {
    const site: Site = {
      siteId: "site-1",
      tenantId: "ten-1",
      name: "تست وردپرس",
      domain: "wp.example",
      status: "active",
      connections: { wordpress: "not_connected", rankmath: "not_connected", gsc: "not_connected" },
      lastSyncAt: null,
    };
    const cap: WordPressCapabilityDto = {
      id: "wpc-1",
      tenant_id: "ten-1",
      site_id: "site-1",
      wp_version: "6.6.2",
      rest_api_available: true,
      gutenberg_supported: true,
      post_types: [{ slug: "post" }],
      categories: [],
      tags: [],
      media_upload_supported: false,
      rankmath_detected: true,
      rankmath_advertised_mode: "rest_meta",
      rankmath_write_verified: false,
      icpe_correlation_meta_advertised: true,
      icpe_correlation_meta_verified: false,
      discovered_at: "2026-12-06T12:00:00Z",
      updated_at: "2026-12-06T12:00:00Z",
    };

    vi.spyOn(icpeClient, "getWordPressCapabilities").mockResolvedValue(cap);
    const discoverSpy = vi
      .spyOn(icpeClient, "discoverWordPressCapabilities")
      .mockResolvedValue(cap);

    const { unmount } = mount(
      <WordPressCapabilitiesDialog site={site} onClose={() => undefined} />,
      "owner",
    );
    await flushUi();

    expect(document.body.textContent).toContain("6.6.2");
    expect(document.body.textContent).toContain("REST Meta (wp/v2/posts)");
    expect(document.body.textContent).toContain("نوشتن Rank Math هنوز با Read-back تأیید نشده");

    const discoverBtn = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("کشف قابلیت‌ها"),
    );
    expect(discoverBtn).toBeTruthy();
    await act(async () => {
      discoverBtn!.click();
    });
    await flushUi();
    expect(discoverSpy).toHaveBeenCalledWith("site-1");

    unmount();
  });

  it("renders exactly one WordPressPublishPanel on SeoEnrichmentPage", async () => {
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
        siteId: "site-1",
        tenantId: "ten-1",
        name: "سایت تست",
        domain: "wp.example",
        status: "active",
        connections: {
          wordpress: "not_connected",
          rankmath: "not_connected",
          gsc: "not_connected",
        },
        lastSyncAt: null,
      },
    ]);
    const project: ContentProjectDto = {
      id: "proj-1",
      site_id: "site-1",
      tenant_id: "ten-1",
      title: "پروژه تست",
      slug: "test-proj",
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
    };
    const article: ArticleDto = {
      id: "art-1",
      project_id: "proj-1",
      site_id: "site-1",
      tenant_id: "ten-1",
      brief_id: "brf-1",
      version: 1,
      status: "approved",
      ready_for_handoff: true,
      title: "مقاله تست",
      slug: "test-article",
      excerpt: null,
      language: "fa",
      blocks: [],
      serialized_html: "<p>test</p>",
      word_count: 1,
      ai_provider_name: null,
      ai_model_key: null,
      ai_correlation_id: null,
      input_tokens: null,
      output_tokens: null,
      measured_cost_usd: null,
      estimated_cost_usd: null,
      cost_basis: "unknown",
      submitted_by: null,
      submitted_at: null,
      reviewed_by: null,
      reviewed_at: null,
      decision_note: null,
      created_at: "2026-12-06T00:00:00Z",
      updated_at: "2026-12-06T00:00:00Z",
    };
    vi.spyOn(icpeClient, "listProjects").mockResolvedValue([project]);
    vi.spyOn(icpeClient, "listArticles").mockResolvedValue([article]);
    vi.spyOn(icpeClient, "listSeoEnrichments").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listTrustedSources").mockResolvedValue([]);
    vi.spyOn(icpeClient, "getWordPressMapping").mockRejectedValue(
      new IcpeApiError(404, "Not found"),
    );
    vi.spyOn(icpeClient, "listSiteWordPressJobs").mockResolvedValue([]);

    const { host, unmount } = mount(
      <SiteProvider>
        <SeoEnrichmentPage initialProjectId="proj-1" initialArticleId="art-1" />
      </SiteProvider>,
    );
    await flushUi(12);

    const matches =
      host.textContent?.match(/تحویل پیش‌نویس به WordPress و همگام‌سازی Rank Math/g) ?? [];
    expect(matches).toHaveLength(1);

    unmount();
  });
});
