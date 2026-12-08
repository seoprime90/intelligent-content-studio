import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { MediaLibraryPage } from "@/features/media/MediaLibraryPage";
import { MediaUploadDropzone } from "@/features/media/MediaUploadDropzone";
import { WordPressMediaSyncSection } from "@/features/media/WordPressMediaSyncSection";
import * as hydratedModule from "@/hooks/use-hydrated";
import {
  IcpeApiError,
  clearAccessToken,
  icpeClient,
  setAccessToken,
  setRefreshHandler,
  type MediaAssetDto,
  type WordPressMediaMappingDto,
  type WordPressMediaSyncJobDto,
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

function makeAsset(overrides: Partial<MediaAssetDto> = {}): MediaAssetDto {
  return {
    id: "med-1",
    tenant_id: "ten-1",
    site_id: "site-1",
    sha256_original: "a".repeat(64),
    original_filename: "hero.jpg",
    mime_type: "image/jpeg",
    byte_size: 120_000,
    derived_byte_size: 45_000,
    width: 1200,
    height: 800,
    title: "تصویر شاخص",
    alt_text: "متن جایگزین فارسی",
    caption: "توضیح تصویر",
    category: "general",
    tags: ["سئو"],
    status: "ready",
    error_code: null,
    error_message: null,
    variants: {},
    preview_url: "https://minio.local/preview.webp",
    thumb_url: "https://minio.local/thumb.webp",
    usage_count: 2,
    deduplicated: false,
    wordpress_mappings: [],
    created_at: "2026-12-08T00:00:00Z",
    updated_at: "2026-12-08T00:00:00Z",
    ...overrides,
  };
}

function makeMapping(overrides: Partial<WordPressMediaMappingDto> = {}): WordPressMediaMappingDto {
  return {
    id: "wmm-1",
    tenant_id: "ten-1",
    site_id: "site-1",
    media_asset_id: "med-1",
    wp_media_object_id: "wmo-1",
    sha256_uploaded: "b".repeat(64),
    wp_media_id: "901",
    wp_source_url: "https://example.com/wp-content/uploads/hero.webp",
    wp_mime_type: "image/webp",
    sync_status: "synced",
    last_error: null,
    last_synced_at: "2026-12-08T00:00:00Z",
    created_at: "2026-12-08T00:00:00Z",
    updated_at: "2026-12-08T00:00:00Z",
    ...overrides,
  };
}

function makeJob(overrides: Partial<WordPressMediaSyncJobDto> = {}): WordPressMediaSyncJobDto {
  return {
    id: "wmj-1",
    tenant_id: "ten-1",
    site_id: "site-1",
    media_asset_id: "med-1",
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
    ...overrides,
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

async function flushUi(cycles = 8) {
  for (let i = 0; i < cycles; i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 5));
    });
  }
}

describe("CP05-PR4 Media Library & WordPress Media Sync UI", () => {
  const cleanups: Array<() => void> = [];

  afterEach(() => {
    while (cleanups.length > 0) cleanups.pop()?.();
    vi.restoreAllMocks();
    clearAccessToken();
    setRefreshHandler(null);
  });

  function renderWithProviders(ui: ReactNode, role: "editor" | "viewer" = "editor") {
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
          <AuthContext.Provider value={makeAuthValue(role)}>
            <SiteProvider>{ui}</SiteProvider>
          </AuthContext.Provider>
        </QueryClientProvider>,
      );
    });
    cleanups.push(() => {
      act(() => root.unmount());
      container.remove();
    });
    return { container, qc };
  }

  it("coordinates concurrent 401 refreshes during XHR multipart upload without duplicate refresh", async () => {
    setAccessToken("expired-token");
    document.cookie = "icpe_csrf=csrf-tok-123";
    const refreshSpy = vi.fn().mockImplementation(async () => {
      await new Promise((r) => setTimeout(r, 10));
      return "fresh-token";
    });
    setRefreshHandler(refreshSpy);

    const sentAuthHeaders: string[] = [];
    const sentCsrfHeaders: string[] = [];
    let attempt = 0;

    class MockXHR {
      withCredentials = false;
      status = 201;
      responseText = "";
      headers: Record<string, string> = {};
      upload = { onprogress: null as ((ev: ProgressEvent) => void) | null };
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      ontimeout: (() => void) | null = null;

      open() {}
      setRequestHeader(k: string, v: string) {
        this.headers[k] = v;
      }
      send() {
        sentAuthHeaders.push(this.headers["Authorization"] ?? "");
        sentCsrfHeaders.push(this.headers["X-CSRF-Token"] ?? "");
        attempt += 1;
        setTimeout(() => {
          if (attempt <= 2) {
            this.status = 401;
            this.responseText = JSON.stringify({ detail: "token expired" });
          } else {
            this.upload.onprogress?.({
              lengthComputable: true,
              loaded: 50,
              total: 100,
            } as ProgressEvent);
            this.status = 201;
            this.responseText = JSON.stringify(makeAsset());
          }
          this.onload?.();
        }, 5);
      }
    }

    const OrigXHR = globalThis.XMLHttpRequest;
    globalThis.XMLHttpRequest = MockXHR as unknown as typeof XMLHttpRequest;
    cleanups.push(() => {
      globalThis.XMLHttpRequest = OrigXHR;
    });

    const progresses: number[] = [];
    const file = new File([new Uint8Array([1, 2, 3])], "test.webp", { type: "image/webp" });
    const [res1, res2] = await Promise.all([
      icpeClient.uploadMediaAsset({ file, onProgress: (p) => progresses.push(p) }),
      icpeClient.uploadMediaAsset({ file }),
    ]);

    expect(res1.id).toBe("med-1");
    expect(res2.id).toBe("med-1");
    expect(refreshSpy).toHaveBeenCalledTimes(1);
    expect(sentCsrfHeaders.every((h) => h === "csrf-tok-123")).toBe(true);
    expect(sentAuthHeaders).toContain("Bearer fresh-token");
    expect(progresses).toContain(100);
  });

  it("renders MediaLibraryPage, enforces viewer RBAC, and handles detail metadata + 409 soft-delete", async () => {
    const asset = makeAsset();
    vi.spyOn(icpeClient, "listMediaAssets").mockResolvedValue({
      items: [asset],
      total: 1,
      limit: 24,
      offset: 0,
    });
    vi.spyOn(icpeClient, "listSiteWordPressMediaMappings").mockResolvedValue([makeMapping()]);
    vi.spyOn(icpeClient, "getMediaAsset").mockResolvedValue({
      ...asset,
      wordpress_mappings: [makeMapping()],
    });
    const deleteSpy = vi
      .spyOn(icpeClient, "deleteMediaAsset")
      .mockRejectedValue(new IcpeApiError(409, "referenced by protected article"));

    // Viewer cannot see upload button
    const viewerView = renderWithProviders(<MediaLibraryPage />, "viewer");
    await flushUi(10);
    expect(viewerView.container.textContent).toContain("تصویر شاخص");
    expect(viewerView.container.textContent).not.toContain("بارگذاری تصویر جدید");

    // Editor can open detail sheet, see protected usage label, and get 409 explanation on delete
    const editorView = renderWithProviders(<MediaLibraryPage />, "editor");
    await flushUi(10);
    expect(editorView.container.textContent).toContain("بارگذاری تصویر جدید");

    const cardBtn = Array.from(editorView.container.querySelectorAll("button")).find((b) =>
      b.getAttribute("aria-label")?.includes("تصویر شاخص"),
    );
    expect(cardBtn).toBeDefined();
    await act(async () => {
      cardBtn?.click();
    });
    await flushUi(10);

    expect(document.body.textContent).toContain("ارجاعات محافظت‌شده در مقالات");

    const delBtn = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("حذف تصویر"),
    );
    await act(async () => {
      delBtn?.click();
    });
    await flushUi(6);

    expect(document.body.textContent).toContain("حذف موقت تصویر از کتابخانه");
    const confirmDel = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تأیید حذف موقت"),
    );
    await act(async () => {
      confirmDel?.click();
    });
    await flushUi(6);

    expect(deleteSpy).toHaveBeenCalledWith("med-1");
    expect(document.body.textContent).toContain("ارجاعات محافظت‌شده مقالات");
  });

  it("never blindly re-uploads on ambiguous 5xx/timeout and runs filename recovery hint", async () => {
    const uploadSpy = vi
      .spyOn(icpeClient, "uploadMediaAsset")
      .mockRejectedValue(new IcpeApiError(504, "Gateway Timeout"));
    const listHintSpy = vi.spyOn(icpeClient, "listMediaAssets").mockResolvedValue({
      items: [],
      total: 0,
      limit: 10,
      offset: 0,
    });

    const { container } = renderWithProviders(<MediaUploadDropzone siteId="site-1" />, "editor");
    await flushUi(6);

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const validFile = new File([new Uint8Array([1, 2, 3])], "ambig.webp", { type: "image/webp" });
    Object.defineProperty(fileInput, "files", { value: [validFile], configurable: true });
    await act(async () => {
      fileInput.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flushUi(4);

    const uploadBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("شروع بارگذاری"),
    );
    await act(async () => {
      uploadBtn?.click();
    });
    await flushUi(8);

    expect(uploadSpy).toHaveBeenCalledTimes(1);
    expect(listHintSpy).toHaveBeenCalledWith({ q: "ambig.webp", limit: 10, offset: 0 });
    expect(container.textContent).toContain("وضعیت بارگذاری نامشخص");
    expect(container.textContent).toContain("بررسی و ارسال مجدد");
  });

  it("does not claim ambiguous recovery for same-name/same-size candidate with mismatched sha256_original", async () => {
    const uploadSpy = vi
      .spyOn(icpeClient, "uploadMediaAsset")
      .mockRejectedValue(new IcpeApiError(504, "Gateway Timeout"));
    const sameNameDifferentContent = makeAsset({
      id: "med-other",
      original_filename: "ambig.webp",
      byte_size: 3,
      sha256_original: "f".repeat(64),
    });
    vi.spyOn(icpeClient, "listMediaAssets").mockResolvedValue({
      items: [sameNameDifferentContent],
      total: 1,
      limit: 10,
      offset: 0,
    });

    const { container } = renderWithProviders(<MediaUploadDropzone siteId="site-1" />, "editor");
    await flushUi(6);

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const validFile = new File([new Uint8Array([1, 2, 3])], "ambig.webp", { type: "image/webp" });
    Object.defineProperty(fileInput, "files", { value: [validFile], configurable: true });
    await act(async () => {
      fileInput.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flushUi(4);

    const uploadBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("شروع بارگذاری"),
    );
    await act(async () => {
      uploadBtn?.click();
    });
    await flushUi(8);

    expect(uploadSpy).toHaveBeenCalledTimes(1);
    expect(container.textContent).not.toContain("تصویر قبلاً ثبت شده بود");
    expect(container.textContent).toContain("وضعیت بارگذاری نامشخص");
    expect(container.textContent).toContain("بررسی و ارسال مجدد");
  });

  it("handles WordPress failed-mapping post-refresh retry and requires_attention recovery without duplicate jobs", async () => {
    const asset = makeAsset();
    const failedMapping = makeMapping({
      sync_status: "failed",
      wp_media_id: null,
      wp_source_url: null,
      last_error: "HTTP 403",
    });

    vi.spyOn(icpeClient, "listSiteWordPressMediaMappings").mockResolvedValue([failedMapping]);
    const enqueueSpy = vi
      .spyOn(icpeClient, "enqueueWordPressMediaUpload")
      .mockImplementation(async () => {
        await new Promise((r) => setTimeout(r, 20));
        return makeJob({ status: "completed", wp_media_id: "901" });
      });

    const view1 = renderWithProviders(
      <WordPressMediaSyncSection asset={asset} siteId="site-1" canEdit={true} />,
      "editor",
    );
    await flushUi(8);

    const retryBtn = Array.from(view1.container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تلاش مجدد"),
    );
    expect(retryBtn).toBeDefined();

    // Concurrent double-click must only trigger one enqueue call while busyAction is set
    await act(async () => {
      retryBtn?.click();
      retryBtn?.click();
    });
    await flushUi(10);
    expect(enqueueSpy).toHaveBeenCalledTimes(1);

    // requires_attention hides retry and supports attach_existing resolution
    vi.spyOn(icpeClient, "listSiteWordPressMediaMappings").mockResolvedValue([
      makeMapping({
        sync_status: "requires_attention",
        wp_media_id: null,
        last_error: "ReadTimeout",
      }),
    ]);
    const resolveSpy = vi
      .spyOn(icpeClient, "resolveWordPressMediaMapping")
      .mockResolvedValue(makeMapping({ sync_status: "synced", wp_media_id: "777" }));

    const view2 = renderWithProviders(
      <WordPressMediaSyncSection asset={asset} siteId="site-1" canEdit={true} />,
      "editor",
    );
    await flushUi(8);

    expect(view2.container.textContent).toContain("بدون تلاش مجدد خودکار");
    expect(
      Array.from(view2.container.querySelectorAll("button")).find((b) =>
        b.textContent?.includes("تلاش مجدد"),
      ),
    ).toBeUndefined();

    const idInput = view2.container.querySelector("#wp-attach-media-id") as HTMLInputElement;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(idInput, "777");
      idInput.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await flushUi(2);

    const attachBtn = Array.from(view2.container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("اتصال به رسانه موجود"),
    );
    await act(async () => {
      attachBtn?.click();
    });
    await flushUi(6);

    expect(resolveSpy).toHaveBeenCalledWith("wmm-1", {
      action: "attach_existing",
      wp_media_id: "777",
      note: undefined,
    });
  });
});
