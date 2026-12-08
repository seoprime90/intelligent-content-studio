import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { MediaPickerDialog } from "@/features/media/MediaPickerDialog";
import { ProductionPage } from "@/features/production/ProductionPage";
import * as hydratedModule from "@/hooks/use-hydrated";
import {
  icpeClient,
  type ArticleDto,
  type ContentProjectDto,
  type MediaAssetDto,
} from "@/lib/api/icpeClient";
import type { Site } from "@/types/domain";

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

const LIVE_SITE: Site = {
  siteId: "site-1",
  tenantId: "ten-1",
  name: "سایت تست",
  domain: "example.com",
  status: "active",
  connections: {
    wordpress: "demo_connected",
    rankmath: "demo_connected",
    gsc: "demo_connected",
  },
  lastSyncAt: null,
};

function makeReadyAsset(id = "med-1"): MediaAssetDto {
  return {
    id,
    tenant_id: "ten-1",
    site_id: "site-1",
    sha256_original: "c".repeat(64),
    original_filename: "chart.webp",
    mime_type: "image/webp",
    byte_size: 40_000,
    derived_byte_size: 20_000,
    width: 800,
    height: 600,
    title: "نمودار سئو",
    alt_text: "نمودار رشد ترافیک",
    caption: "توضیح نمودار",
    category: "diagram",
    tags: [],
    status: "ready",
    error_code: null,
    error_message: null,
    variants: {},
    preview_url: "https://minio.local/chart.webp",
    thumb_url: "https://minio.local/chart-thumb.webp",
    usage_count: 0,
    deduplicated: false,
    wordpress_mappings: [],
    created_at: "2026-12-08T00:00:00Z",
    updated_at: "2026-12-08T00:00:00Z",
  };
}

async function flushUi(cycles = 8) {
  for (let i = 0; i < cycles; i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 5));
    });
  }
}

describe("CP05-PR4 MediaPickerDialog & Article Integration", () => {
  const cleanups: Array<() => void> = [];

  afterEach(() => {
    while (cleanups.length > 0) cleanups.pop()?.();
    vi.restoreAllMocks();
  });

  function renderWithProviders(ui: ReactNode) {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);
    vi.spyOn(icpeClient, "health").mockResolvedValue({
      status: "ok",
      database: "ok",
      redis: "ok",
      nine_router_configured: false,
    });
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([LIVE_SITE]);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    act(() => {
      root.render(
        <QueryClientProvider client={qc}>
          <AuthContext.Provider value={makeAuthValue()}>
            <SiteProvider>{ui}</SiteProvider>
          </AuthContext.Provider>
        </QueryClientProvider>,
      );
    });
    cleanups.push(() => {
      act(() => root.unmount());
      container.remove();
    });
    return { container };
  }

  it("blocks unsynchronized assets when requireWordPressSynced=true and preserves external URL tab", async () => {
    const asset = makeReadyAsset("med-unsynced");
    vi.spyOn(icpeClient, "listMediaAssets").mockResolvedValue({
      items: [asset],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(icpeClient, "listSiteWordPressMediaMappings").mockResolvedValue([]);

    const onSelect = vi.fn();
    renderWithProviders(
      <MediaPickerDialog
        open={true}
        onOpenChange={() => {}}
        siteId="site-1"
        requireWordPressSynced={true}
        onSelect={onSelect}
      />,
    );
    await flushUi(10);

    const assetBtn = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("نمودار سئو"),
    );
    await act(async () => {
      assetBtn?.click();
    });
    await flushUi(4);

    expect(document.body.textContent).toContain("تصویر با وردپرس همگام‌سازی نشده است");
    const confirmBtn = Array.from(document.body.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "انتخاب تصویر",
    ) as HTMLButtonElement;
    expect(confirmBtn.disabled).toBe(true);
    expect(onSelect).not.toHaveBeenCalled();

    // External URL compatibility tab
    const extTab = Array.from(document.body.querySelectorAll('[role="tab"]')).find((t) =>
      t.textContent?.includes("لینک تصویر خارجی"),
    ) as HTMLElement;
    await act(async () => {
      extTab.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 }));
      extTab.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, button: 0 }));
      extTab.click();
    });
    await flushUi(6);

    const srcInput = document.body.querySelector("#picker-external-src") as HTMLInputElement;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(srcInput, "https://cdn.example.com/ext.webp");
      srcInput.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await flushUi(2);

    const extConfirm = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تأیید لینک تصویر"),
    );
    await act(async () => {
      extConfirm?.click();
    });
    await flushUi(2);

    expect(onSelect).toHaveBeenCalledWith({
      type: "core/image",
      src: "https://cdn.example.com/ext.webp",
      media_asset_id: null,
      alt: "نمودار رشد ترافیک",
      caption: "توضیح نمودار",
    });
  });

  it("prevents duplicate WordPress enqueue calls on rapid double-click in MediaPickerDialog", async () => {
    const asset = makeReadyAsset("med-sync-race");
    vi.spyOn(icpeClient, "listMediaAssets").mockResolvedValue({
      items: [asset],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(icpeClient, "listSiteWordPressMediaMappings").mockResolvedValue([]);
    const enqueueSpy = vi
      .spyOn(icpeClient, "enqueueWordPressMediaUpload")
      .mockImplementation(async () => {
        await new Promise((r) => setTimeout(r, 20));
        return {
          id: "wmj-1",
          tenant_id: "ten-1",
          site_id: "site-1",
          media_asset_id: "med-sync-race",
          status: "queued",
          worker_id: null,
          fencing_token: 0,
          lease_expires_at: null,
          attempt_count: 0,
          max_attempts: 3,
          next_retry_at: null,
          approved_by: "editor@example.com",
          approved_at: "2026-12-08T00:00:00Z",
          wp_media_id: null,
          error_code: null,
          error_message: null,
          started_at: null,
          completed_at: null,
          created_at: "2026-12-08T00:00:00Z",
          updated_at: "2026-12-08T00:00:00Z",
        };
      });

    renderWithProviders(
      <MediaPickerDialog
        open={true}
        onOpenChange={() => {}}
        siteId="site-1"
        requireWordPressSynced={true}
        onSelect={vi.fn()}
      />,
    );
    await flushUi(10);

    const assetBtn = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("نمودار سئو"),
    );
    await act(async () => {
      assetBtn?.click();
    });
    await flushUi(4);

    const syncBtn = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("ارسال به وردپرس"),
    );
    expect(syncBtn).toBeDefined();

    await act(async () => {
      syncBtn?.click();
      syncBtn?.click();
    });
    await flushUi(10);

    expect(enqueueSpy).toHaveBeenCalledTimes(1);
  });

  it("persists internal media_asset_id and external src blocks in ProductionPage without triggering WP sync", async () => {
    const project: ContentProjectDto = {
      id: "proj-1",
      site_id: "site-1",
      tenant_id: "ten-1",
      title: "پروژه تستی",
      slug: "test-project",
      status: "approved",
      language: "fa",
      created_by: "editor@example.com",
      approved_brief_id: "brf-1",
      approved_article_id: null,
      approved_seo_enrichment_id: null,
      keywords: [],
      latest_brief: null,
      created_at: "2026-12-08T00:00:00Z",
      updated_at: "2026-12-08T00:00:00Z",
    };
    const article: ArticleDto = {
      id: "art-1",
      project_id: "proj-1",
      site_id: "site-1",
      tenant_id: "ten-1",
      brief_id: "brf-1",
      version: 1,
      status: "draft",
      ready_for_handoff: false,
      title: "مقاله با تصویر",
      slug: null,
      excerpt: null,
      language: "fa",
      blocks: [
        {
          type: "core/image",
          src: "https://cdn.example.com/legacy.jpg",
          media_asset_id: null,
          alt: "تصویر قدیمی",
          caption: "",
        },
      ],
      serialized_html: "<p>init</p>",
      word_count: 10,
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
      created_at: "2026-12-08T00:00:00Z",
      updated_at: "2026-12-08T00:00:00Z",
    };

    vi.spyOn(icpeClient, "listProjects").mockResolvedValue([project]);
    vi.spyOn(icpeClient, "listArticles").mockResolvedValue([article]);
    vi.spyOn(icpeClient, "listMediaAssets").mockResolvedValue({
      items: [makeReadyAsset("med-99")],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(icpeClient, "listSiteWordPressMediaMappings").mockResolvedValue([]);
    const wpUploadSpy = vi.spyOn(icpeClient, "enqueueWordPressMediaUpload");
    const updateArticleSpy = vi
      .spyOn(icpeClient, "updateArticle")
      .mockResolvedValue({ ...article, version: 2 });

    const { container } = renderWithProviders(<ProductionPage initialProjectId="proj-1" />);
    await flushUi(10);

    expect(container.textContent).toContain("لینک خارجی: https://cdn.example.com/legacy.jpg");

    const addImgBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("افزودن تصویر"),
    );
    await act(async () => {
      addImgBtn?.click();
    });
    await flushUi(10);

    const pickAssetBtn = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("نمودار سئو"),
    );
    await act(async () => {
      pickAssetBtn?.click();
    });
    await flushUi(4);

    const confirmBtn = Array.from(document.body.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "انتخاب تصویر",
    );
    await act(async () => {
      confirmBtn?.click();
    });
    await flushUi(4);

    expect(wpUploadSpy).not.toHaveBeenCalled();

    const saveBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("ذخیره ویرایش‌ها"),
    );
    await act(async () => {
      saveBtn?.click();
    });
    await flushUi(6);

    expect(updateArticleSpy).toHaveBeenCalledWith("proj-1", "art-1", {
      title: "مقاله با تصویر",
      excerpt: null,
      blocks: [
        {
          type: "core/image",
          src: "https://cdn.example.com/legacy.jpg",
          media_asset_id: null,
          alt: "تصویر قدیمی",
          caption: "",
        },
        {
          type: "core/image",
          media_asset_id: "med-99",
          src: "",
          alt: "نمودار رشد ترافیک",
          caption: "توضیح نمودار",
        },
      ],
    });
  });
});
