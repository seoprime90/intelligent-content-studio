import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import { SettingsPage } from "@/features/settings/SettingsPage";
import { IcpeApiError, icpeClient } from "@/lib/api/icpeClient";
import type { Site } from "@/types/domain";
import type { TenantInvitationDto, TenantMemberDto, TenantSettingsDto } from "@/types/settings";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ to, children, ...props }: { to: string; children: ReactNode }) => (
    <a href={to} {...props}>
      {children}
    </a>
  ),
}));

function makeAuthValue(
  role: "owner" | "admin" | "editor" | "viewer" = "owner",
  overrides: Partial<AuthContextValue> = {},
): AuthContextValue {
  return {
    status: "authenticated",
    user: {
      id: "user-1",
      email: "owner@example.com",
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

const VIRTUAL_SETTINGS: TenantSettingsDto = {
  tenant_id: "ten-1",
  workspace_display_name: null,
  default_locale: "fa-IR",
  default_tone: "professional",
  default_site_id: null,
  media_quota_bytes: 1_073_741_824,
  media_quota_count: 500,
  updated_at: null,
};

const SAMPLE_SITES: Site[] = [
  {
    siteId: "site-1",
    tenantId: "ten-1",
    name: "سایت اول",
    domain: "one.example.com",
    status: "active",
    connections: { wordpress: "not_connected", rankmath: "not_connected", gsc: "not_connected" },
    lastSyncAt: null,
  },
];

const SAMPLE_MEMBERS: TenantMemberDto[] = [
  {
    user_id: "u-owner",
    email: "owner@example.com",
    display_name: "مالک اول",
    role: "owner",
    status: "active",
    user_status: "active",
    is_default: true,
    invited_by: null,
    last_login_at: "2026-12-01T10:00:00Z",
    created_at: "2026-11-01T10:00:00Z",
  },
  {
    user_id: "u-editor",
    email: "editor@example.com",
    display_name: "ویرایشگر نمونه",
    role: "editor",
    status: "active",
    user_status: "active",
    is_default: false,
    invited_by: "u-owner",
    last_login_at: null,
    created_at: "2026-11-15T10:00:00Z",
  },
];

const SAMPLE_INVITATIONS: TenantInvitationDto[] = [
  {
    id: "inv-pending",
    tenant_id: "ten-1",
    email: "pending@example.com",
    role: "editor",
    kind: "new_user",
    invited_by: "u-owner",
    expires_at: "2026-12-30T10:00:00Z",
    accepted_at: null,
    created_at: "2026-12-01T10:00:00Z",
  },
  {
    id: "inv-owner",
    tenant_id: "ten-1",
    email: "newowner@example.com",
    role: "owner",
    kind: "new_user",
    invited_by: "u-owner",
    expires_at: "2026-12-30T10:00:00Z",
    accepted_at: null,
    created_at: "2026-12-01T10:00:00Z",
  },
];

async function flushUi() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

async function clickTab(container: HTMLElement, label: string) {
  const trigger = Array.from(container.querySelectorAll('[role="tab"]')).find((el) =>
    el.textContent?.includes(label),
  ) as HTMLElement | undefined;
  expect(trigger).toBeDefined();
  await act(async () => {
    trigger!.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    trigger!.click();
  });
  await flushUi();
}

function setInputValue(input: HTMLInputElement | HTMLSelectElement, value: string) {
  const proto =
    input instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

describe("CP06-PR5 Workspace Settings UI", () => {
  let container: HTMLDivElement;
  let root: ReturnType<typeof createRoot>;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);
    localStorage.clear();
    sessionStorage.clear();
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
    localStorage.clear();
    sessionStorage.clear();
  });

  function renderSettings(role: "owner" | "admin" | "editor" | "viewer" = "owner") {
    return act(async () => {
      root.render(
        <AuthContext.Provider value={makeAuthValue(role)}>
          <SettingsPage />
        </AuthContext.Provider>,
      );
    });
  }

  it.each(["editor", "viewer"] as const)(
    "blocks %s role from accessing settings and makes no API calls",
    async (role) => {
      const getSettingsSpy = vi.spyOn(icpeClient, "getTenantSettings");
      const listMembersSpy = vi.spyOn(icpeClient, "listTenantMembers");

      await renderSettings(role);
      await flushUi();

      expect(container.textContent).toContain("دسترسی غیرمجاز");
      expect(getSettingsSpy).not.toHaveBeenCalled();
      expect(listMembersSpy).not.toHaveBeenCalled();
    },
  );

  it("loads virtual defaults, site options, read-only media quota, and saves PATCH", async () => {
    vi.spyOn(icpeClient, "getTenantSettings").mockResolvedValue(VIRTUAL_SETTINGS);
    vi.spyOn(icpeClient, "listSites").mockResolvedValue(SAMPLE_SITES);
    const patchSpy = vi.spyOn(icpeClient, "updateTenantSettings").mockResolvedValue({
      ...VIRTUAL_SETTINGS,
      workspace_display_name: "استودیوی سپهر",
      default_locale: "en-US",
      default_site_id: "site-1",
      updated_at: "2026-12-08T10:00:00Z",
    });

    await renderSettings("admin");
    await flushUi();

    expect(container.textContent).toContain("تنظیمات پیش‌فرض سامانه فعال است");
    expect(container.querySelector('[data-testid="media-quota-bytes"]')?.textContent).toContain(
      "1.00 GiB",
    );
    expect(container.querySelector('[data-testid="media-quota-count"]')?.textContent).toContain(
      "۵۰۰",
    );

    const nameInput = container.querySelector("#workspace-display-name") as HTMLInputElement;
    const localeSelect = container.querySelector("#default-locale") as HTMLSelectElement;
    const siteSelect = container.querySelector("#default-site-id") as HTMLSelectElement;

    await act(async () => {
      setInputValue(nameInput, "استودیوی سپهر");
      setInputValue(localeSelect, "en-US");
      setInputValue(siteSelect, "site-1");
    });

    expect(container.textContent).toContain("تغییرات ذخیره‌نشده");

    const form = container.querySelector("form") as HTMLFormElement;
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await flushUi();

    expect(patchSpy).toHaveBeenCalledWith({
      workspace_display_name: "استودیوی سپهر",
      default_locale: "en-US",
      default_tone: "professional",
      default_site_id: "site-1",
    });
    expect(container.textContent).toContain("تنظیمات فضای کاری با موفقیت ذخیره شد.");
  });

  it("handles settings load error and PATCH validation/API errors cleanly", async () => {
    const getSpy = vi
      .spyOn(icpeClient, "getTenantSettings")
      .mockRejectedValueOnce(new IcpeApiError(500, "خطای داخلی سرور"))
      .mockResolvedValueOnce(VIRTUAL_SETTINGS);
    vi.spyOn(icpeClient, "listSites").mockResolvedValue(SAMPLE_SITES);
    vi.spyOn(icpeClient, "updateTenantSettings").mockRejectedValue(
      new IcpeApiError(404, "Site not found"),
    );

    await renderSettings("owner");
    await flushUi();

    expect(container.textContent).toContain("خطای داخلی سرور");
    const retryBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تلاش مجدد"),
    ) as HTMLButtonElement;
    await act(async () => {
      retryBtn.click();
    });
    await flushUi();
    expect(getSpy).toHaveBeenCalledTimes(2);

    const nameInput = container.querySelector("#workspace-display-name") as HTMLInputElement;
    await act(async () => {
      setInputValue(nameInput, "تست");
    });
    const form = container.querySelector("form") as HTMLFormElement;
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await flushUi();

    expect(container.textContent).toContain("سایت انتخاب‌شده یافت نشد");
  });

  it("enforces admin owner-protection, supports confirmed role/status updates, and surfaces 409", async () => {
    vi.spyOn(icpeClient, "getTenantSettings").mockResolvedValue(VIRTUAL_SETTINGS);
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([]);
    const listMembersSpy = vi
      .spyOn(icpeClient, "listTenantMembers")
      .mockResolvedValue(SAMPLE_MEMBERS);
    const updateMemberSpy = vi
      .spyOn(icpeClient, "updateTenantMember")
      .mockResolvedValueOnce({ ...SAMPLE_MEMBERS[1]!, status: "suspended" })
      .mockRejectedValueOnce(new IcpeApiError(409, "Cannot demote the last active owner."));

    await renderSettings("admin");
    await flushUi();
    await clickTab(container, "اعضا و نقش‌ها");

    // Admin cannot see owner role select for owner row and cannot assign owner role
    expect(container.querySelector('select[aria-label="نقش مالک اول"]')).toBeNull();
    expect(container.textContent).toContain("محافظت‌شده (مالک)");
    const editorRoleSelect = container.querySelector(
      'select[aria-label="نقش ویرایشگر نمونه"]',
    ) as HTMLSelectElement;
    const optionValues = Array.from(editorRoleSelect.options).map((o) => o.value);
    expect(optionValues).not.toContain("owner");
    expect(optionValues).toEqual(["admin", "editor", "viewer"]);

    // Suspend editor via confirmation dialog
    const suspendBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تعلیق"),
    ) as HTMLButtonElement;
    await act(async () => {
      suspendBtn.click();
    });
    await flushUi();

    const confirmBtn = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تأیید و اعمال"),
    ) as HTMLButtonElement;
    await act(async () => {
      confirmBtn.click();
    });
    await flushUi();

    expect(updateMemberSpy).toHaveBeenCalledWith("u-editor", { status: "suspended" });
    expect(listMembersSpy).toHaveBeenCalledTimes(2);

    // Trigger 409 conflict
    await act(async () => {
      setInputValue(editorRoleSelect, "admin");
    });
    await flushUi();
    const confirmRoleBtn = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تأیید و اعمال"),
    ) as HTMLButtonElement;
    await act(async () => {
      confirmRoleBtn.click();
    });
    await flushUi();

    expect(container.textContent).toContain("Cannot demote the last active owner.");
  });

  it("handles invitations, ephemeral one-time token security, resend, revoke, and admin restrictions", async () => {
    vi.spyOn(icpeClient, "getTenantSettings").mockResolvedValue(VIRTUAL_SETTINGS);
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listTenantInvitations").mockResolvedValue(SAMPLE_INVITATIONS);
    const createInviteSpy = vi
      .spyOn(icpeClient, "createTenantInvitation")
      .mockResolvedValueOnce({
        invitation: {
          ...SAMPLE_INVITATIONS[0]!,
          id: "inv-new-1",
          email: "newuser@example.com",
          kind: "new_user",
        },
        one_time_invite_token: "tok_secret_one_time_123",
      })
      .mockResolvedValueOnce({
        invitation: {
          ...SAMPLE_INVITATIONS[0]!,
          id: "inv-existing-1",
          email: "existing@example.com",
          kind: "existing_user",
        },
        one_time_invite_token: null,
      });
    const resendSpy = vi.spyOn(icpeClient, "resendTenantInvitation").mockResolvedValue({
      invitation: SAMPLE_INVITATIONS[0]!,
      one_time_invite_token: "tok_resent_456",
    });
    const revokeSpy = vi.spyOn(icpeClient, "revokeTenantInvitation").mockResolvedValue(undefined);
    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: writeTextMock },
    });

    await renderSettings("admin");
    await flushUi();
    await clickTab(container, "دعوت‌نامه‌ها");

    // Admin cannot select owner in invite form and cannot manage owner invitation row
    const inviteRoleSelect = container.querySelector("#invite-role") as HTMLSelectElement;
    expect(Array.from(inviteRoleSelect.options).map((o) => o.value)).not.toContain("owner");
    expect(container.textContent).toContain("محافظت‌شده (مالک)");

    // Create new-user invitation -> displays ephemeral one-time token
    const emailInput = container.querySelector("#invite-email") as HTMLInputElement;
    await act(async () => {
      setInputValue(emailInput, "newuser@example.com");
    });
    const form = container.querySelector("form") as HTMLFormElement;
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await flushUi();

    expect(createInviteSpy).toHaveBeenCalledWith({
      email: "newuser@example.com",
      role: "editor",
    });
    const tokenEl = container.querySelector('[data-testid="one-time-invite-token-value"]');
    expect(tokenEl?.textContent).toBe("tok_secret_one_time_123");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);

    const copyBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("کپی توکن"),
    ) as HTMLButtonElement;
    await act(async () => {
      copyBtn.click();
    });
    expect(writeTextMock).toHaveBeenCalledWith("tok_secret_one_time_123");

    // Create existing-user invitation -> no token banner
    await act(async () => {
      setInputValue(emailInput, "existing@example.com");
    });
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await flushUi();
    expect(container.querySelector('[data-testid="one-time-invite-token-value"]')).toBeNull();
    expect(container.textContent).toContain("توکن یک‌بارمصرف برای کاربران موجود صادر نمی‌شود");

    // Resend invitation with confirmation
    const resendBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("ارسال مجدد"),
    ) as HTMLButtonElement;
    await act(async () => {
      resendBtn.click();
    });
    await flushUi();
    const confirmResendBtn = Array.from(document.body.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "تأیید",
    ) as HTMLButtonElement;
    await act(async () => {
      confirmResendBtn.click();
    });
    await flushUi();
    expect(resendSpy).toHaveBeenCalledWith("inv-pending");
    expect(
      container.querySelector('[data-testid="one-time-invite-token-value"]')?.textContent,
    ).toBe("tok_resent_456");

    // Revoke invitation with confirmation
    const revokeBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("لغو دعوت"),
    ) as HTMLButtonElement;
    await act(async () => {
      revokeBtn.click();
    });
    await flushUi();
    const confirmRevokeBtn = Array.from(document.body.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "تأیید",
    ) as HTMLButtonElement;
    await act(async () => {
      confirmRevokeBtn.click();
    });
    await flushUi();
    expect(revokeSpy).toHaveBeenCalledWith("inv-pending");
  });

  it("does not activate demo mode on loading or service_unavailable, and shows demo notice only when explicitly unauthenticated", async () => {
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(true);
    const getSettingsSpy = vi.spyOn(icpeClient, "getTenantSettings");

    // 1. loading
    await act(async () => {
      root.render(
        <AuthContext.Provider
          value={makeAuthValue("owner", { status: "loading", activeTenant: null })}
        >
          <SettingsPage />
        </AuthContext.Provider>,
      );
    });
    await flushUi();
    expect(container.textContent).toContain("در حال بررسی وضعیت نشست");
    expect(container.textContent).not.toContain("حالت نمایشی فعال است");
    expect(getSettingsSpy).not.toHaveBeenCalled();

    // 2. service_unavailable
    await act(async () => {
      root.render(
        <AuthContext.Provider
          value={makeAuthValue("owner", { status: "service_unavailable", activeTenant: null })}
        >
          <SettingsPage />
        </AuthContext.Provider>,
      );
    });
    await flushUi();
    expect(container.textContent).toContain("سرویس احراز هویت در دسترس نیست");
    expect(container.textContent).not.toContain("حالت نمایشی فعال است");
    expect(getSettingsSpy).not.toHaveBeenCalled();

    // 3. explicit unauthenticated -> demo notice
    await act(async () => {
      root.render(
        <AuthContext.Provider
          value={makeAuthValue("owner", { status: "unauthenticated", activeTenant: null })}
        >
          <SettingsPage />
        </AuthContext.Provider>,
      );
    });
    await flushUi();
    expect(container.textContent).toContain("حالت نمایشی فعال است");
    expect(getSettingsSpy).not.toHaveBeenCalled();
  });
});
