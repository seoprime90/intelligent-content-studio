import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AcceptInvitePage } from "@/features/auth/AcceptInvitePage";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import { ChangePasswordPage } from "@/features/auth/ChangePasswordPage";
import { InvitationsPage } from "@/features/auth/InvitationsPage";
import { LoginPage, sanitizeRedirectPath } from "@/features/auth/LoginPage";
import { IcpeApiError, icpeClient } from "@/lib/api/icpeClient";

function makeAuthMock(overrides?: Partial<AuthContextValue>): AuthContextValue {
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

function setInputValue(input: HTMLInputElement, value: string): void {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

describe("AUTH-07-T4 auth & invitation UI", () => {
  const cleanups: Array<() => void> = [];

  function mount(ui: ReactNode) {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    act(() => {
      root.render(ui);
    });
    cleanups.push(() => {
      act(() => {
        root.unmount();
      });
      container.remove();
    });
    return container;
  }

  afterEach(() => {
    while (cleanups.length > 0) {
      cleanups.pop()?.();
    }
    vi.restoreAllMocks();
  });

  it("sanitizes redirect paths and routes login based on must_change_password", async () => {
    expect(sanitizeRedirectPath("/keywords")).toBe("/keywords");
    expect(sanitizeRedirectPath("//evil.example")).toBe("/");
    expect(sanitizeRedirectPath("https://evil.example")).toBe("/");

    const loginMock = vi
      .fn()
      .mockResolvedValueOnce({
        access_token: "tok",
        token_type: "bearer",
        expires_in: 900,
        csrf_token: "csrf",
        user: {
          id: "u1",
          email: "u@example.com",
          display_name: "User",
          status: "active",
          must_change_password: true,
          is_platform_admin: false,
          last_login_at: null,
        },
        active_tenant: {
          id: "ten_1",
          name: "T1",
          role: "owner",
          status: "active",
          is_default: true,
        },
        memberships: [],
      })
      .mockRejectedValueOnce(new IcpeApiError(401, "Invalid email or password"));

    const onNavigate = vi.fn();
    const container = mount(
      <AuthContext.Provider value={makeAuthMock({ login: loginMock })}>
        <LoginPage redirectTo="/keywords" onNavigate={onNavigate} />
      </AuthContext.Provider>,
    );

    const emailInput = container.querySelector<HTMLInputElement>("#login-email")!;
    const pwInput = container.querySelector<HTMLInputElement>("#login-password")!;
    const form = container.querySelector("form")!;

    await act(async () => {
      setInputValue(emailInput, "u@example.com");
      setInputValue(pwInput, "TempPassword!123");
    });
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    expect(onNavigate).toHaveBeenCalledWith("/change-password");

    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    expect(container.textContent).toContain("Invalid email or password");
  });

  it("validates password change, submits, and navigates to /login without auto-refresh", async () => {
    const changePasswordMock = vi.fn().mockResolvedValue(undefined);
    const onNavigate = vi.fn();

    const container = mount(
      <AuthContext.Provider
        value={makeAuthMock({
          status: "authenticated",
          mustChangePassword: true,
          changePassword: changePasswordMock,
        })}
      >
        <ChangePasswordPage onNavigate={onNavigate} />
      </AuthContext.Provider>,
    );

    expect(container.textContent).toContain("تغییر رمز عبور موقت");

    const cur = container.querySelector<HTMLInputElement>("#cp-current")!;
    const next = container.querySelector<HTMLInputElement>("#cp-new")!;
    const confirm = container.querySelector<HTMLInputElement>("#cp-confirm")!;
    const form = container.querySelector("form")!;

    await act(async () => {
      setInputValue(cur, "TempPassword!123");
      setInputValue(next, "NewStrongPassword!456");
      setInputValue(confirm, "NewStrongPassword!456");
    });
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });

    expect(changePasswordMock).toHaveBeenCalledWith({
      current_password: "TempPassword!123",
      new_password: "NewStrongPassword!456",
    });
    expect(onNavigate).toHaveBeenCalledWith("/login?reason=password_changed");
  });

  it("accepts new-user invitation and redirects to /login", async () => {
    const acceptSpy = vi.spyOn(icpeClient, "acceptInvitation").mockResolvedValue({
      user: {
        id: "u2",
        email: "new@example.com",
        display_name: "New User",
        status: "active",
        must_change_password: false,
        is_platform_admin: false,
        last_login_at: null,
      },
      tenant_id: "ten_1",
      role: "editor",
    });
    const onNavigate = vi.fn();

    const container = mount(
      <AcceptInvitePage initialToken="invite-tok-1" onNavigate={onNavigate} />,
    );

    const name = container.querySelector<HTMLInputElement>("#invite-name")!;
    const pw = container.querySelector<HTMLInputElement>("#invite-password")!;
    const confirm = container.querySelector<HTMLInputElement>("#invite-confirm")!;
    const form = container.querySelector("form")!;

    await act(async () => {
      setInputValue(name, "New User");
      setInputValue(pw, "StrongInvitePass!123");
      setInputValue(confirm, "StrongInvitePass!123");
    });
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });

    expect(acceptSpy).toHaveBeenCalledWith({
      token: "invite-tok-1",
      display_name: "New User",
      password: "StrongInvitePass!123",
    });
    expect(onNavigate).toHaveBeenCalledWith("/login?reason=invite_accepted");
  });

  it("lists and accepts pending invitations for authenticated users", async () => {
    vi.spyOn(icpeClient, "listPendingInvitations").mockResolvedValue([
      {
        id: "inv_1",
        tenant_id: "ten_2",
        tenant_name: "Workspace Two",
        role: "editor",
        invited_by: "usr_owner",
        expires_at: "2026-12-10T00:00:00Z",
        created_at: "2026-12-01T00:00:00Z",
      },
    ]);
    const acceptExistingSpy = vi.spyOn(icpeClient, "acceptExistingInvitation").mockResolvedValue({
      tenant_id: "ten_2",
      tenant_name: "Workspace Two",
      role: "editor",
      status: "active",
    });

    const container = mount(
      <AuthContext.Provider value={makeAuthMock({ status: "authenticated" })}>
        <InvitationsPage />
      </AuthContext.Provider>,
    );

    await vi.waitFor(() => {
      expect(container.textContent).toContain("Workspace Two");
    });

    const acceptBtn = Array.from(container.querySelectorAll("button")).find((btn) =>
      btn.textContent?.includes("پذیرش دعوت‌نامه"),
    )!;
    await act(async () => {
      acceptBtn.click();
    });

    expect(acceptExistingSpy).toHaveBeenCalledWith("inv_1");
    expect(container.textContent).toContain("عضویت شما در فضای کاری «Workspace Two» فعال شد.");
  });
});
