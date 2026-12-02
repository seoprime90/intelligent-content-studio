import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SidebarFooter, SidebarNav } from "@/components/layout/SidebarNav";
import { TopBar } from "@/components/layout/TopBar";
import { AuthContext } from "@/features/auth/AuthContext";
import { AuthGuard } from "@/features/auth/AuthGuard";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicy from "@/features/auth/demoPolicy";

let mockPathname = "/";
const mockNavigate = vi.fn();

vi.mock("@tanstack/react-router", async () => {
  const actual =
    await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
  return {
    ...actual,
    useRouterState: (opts?: { select?: (s: { location: { pathname: string } }) => unknown }) => {
      const state = { location: { pathname: mockPathname } };
      return opts?.select ? opts.select(state) : state;
    },
    useNavigate: () => mockNavigate,
    Link: ({
      to,
      children,
      ...rest
    }: {
      to: string;
      children: ReactNode;
      [key: string]: unknown;
    }) => (
      <a href={to} {...(rest as Record<string, unknown>)}>
        {children}
      </a>
    ),
  };
});

function makeAuthMock(overrides?: Partial<AuthContextValue>): AuthContextValue {
  return {
    status: "unauthenticated",
    user: null,
    activeTenant: null,
    memberships: [],
    mustChangePassword: false,
    webLocksSupported: true,
    login: vi.fn(),
    logout: vi.fn().mockResolvedValue(undefined),
    logoutAll: vi.fn().mockResolvedValue(undefined),
    switchTenant: vi.fn().mockResolvedValue(undefined),
    changePassword: vi.fn().mockResolvedValue(undefined),
    retryBootstrap: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
}

const AUTH_USER = {
  id: "u1",
  email: "ali@example.com",
  display_name: "علی رضایی",
  status: "active",
  must_change_password: false,
  is_platform_admin: false,
  last_login_at: null,
};

const TENANT_A = {
  id: "ten_1",
  name: "فضای اول",
  role: "owner",
  status: "active",
  is_default: true,
};

const TENANT_B = {
  id: "ten_2",
  name: "فضای دوم",
  role: "editor",
  status: "active",
  is_default: false,
};

describe("AUTH-07-T5 Application Shell & Authorization", () => {
  const cleanups: Array<() => void> = [];

  function mount(ui: ReactNode, queryClient = new QueryClient()) {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    act(() => {
      root.render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
    });
    cleanups.push(() => {
      act(() => {
        root.unmount();
      });
      container.remove();
    });
    return { container, queryClient };
  }

  afterEach(() => {
    while (cleanups.length > 0) {
      cleanups.pop()?.();
    }
    mockPathname = "/";
    mockNavigate.mockReset();
    vi.restoreAllMocks();
  });

  describe("AuthGuard", () => {
    it("redirects unauthenticated users on protected routes to /login?redirect=<pathname> without flashing content", () => {
      mockPathname = "/keywords";
      const auth = makeAuthMock({ status: "unauthenticated" });

      const { container } = mount(
        <AuthContext.Provider value={auth}>
          <AuthGuard>
            <div>PROTECTED_CONTENT</div>
          </AuthGuard>
        </AuthContext.Provider>,
      );

      expect(container.textContent).not.toContain("PROTECTED_CONTENT");
      expect(mockNavigate).toHaveBeenCalledWith({
        to: "/login",
        search: { redirect: "/keywords" },
        replace: true,
      });
    });

    it("renders /login directly when unauthenticated and redirects away when authenticated", () => {
      mockPathname = "/login";
      const unauth = makeAuthMock({ status: "unauthenticated" });
      const { container: c1 } = mount(
        <AuthContext.Provider value={unauth}>
          <AuthGuard>
            <div>LOGIN_FORM</div>
          </AuthGuard>
        </AuthContext.Provider>,
      );
      expect(c1.textContent).toContain("LOGIN_FORM");
      expect(mockNavigate).not.toHaveBeenCalled();

      const authed = makeAuthMock({
        status: "authenticated",
        user: AUTH_USER,
        activeTenant: TENANT_A,
        mustChangePassword: true,
      });
      mount(
        <AuthContext.Provider value={authed}>
          <AuthGuard>
            <div>LOGIN_FORM</div>
          </AuthGuard>
        </AuthContext.Provider>,
      );
      expect(mockNavigate).toHaveBeenCalledWith({
        to: "/change-password",
        replace: true,
      });
    });

    it("redirects authenticated users with mustChangePassword=true to /change-password", () => {
      mockPathname = "/projects";
      const auth = makeAuthMock({
        status: "authenticated",
        user: { ...AUTH_USER, must_change_password: true },
        activeTenant: TENANT_A,
        mustChangePassword: true,
      });

      const { container } = mount(
        <AuthContext.Provider value={auth}>
          <AuthGuard>
            <div>PROJECTS_PAGE</div>
          </AuthGuard>
        </AuthContext.Provider>,
      );

      expect(container.textContent).not.toContain("PROJECTS_PAGE");
      expect(mockNavigate).toHaveBeenCalledWith({
        to: "/change-password",
        replace: true,
      });
    });

    it("allows unauthenticated access to /accept-invite but redirects mustChangePassword=true users to /change-password", () => {
      mockPathname = "/accept-invite";
      const unauth = makeAuthMock({ status: "unauthenticated" });
      const { container: c1 } = mount(
        <AuthContext.Provider value={unauth}>
          <AuthGuard>
            <div>ACCEPT_INVITE_FORM</div>
          </AuthGuard>
        </AuthContext.Provider>,
      );
      expect(c1.textContent).toContain("ACCEPT_INVITE_FORM");
      expect(mockNavigate).not.toHaveBeenCalled();

      const mustChangeAuth = makeAuthMock({
        status: "authenticated",
        user: { ...AUTH_USER, must_change_password: true },
        activeTenant: TENANT_A,
        mustChangePassword: true,
      });
      const { container: c2 } = mount(
        <AuthContext.Provider value={mustChangeAuth}>
          <AuthGuard>
            <div>ACCEPT_INVITE_FORM</div>
          </AuthGuard>
        </AuthContext.Provider>,
      );
      expect(c2.textContent).not.toContain("ACCEPT_INVITE_FORM");
      expect(mockNavigate).toHaveBeenCalledWith({
        to: "/change-password",
        replace: true,
      });
    });

    it("renders ServiceUnavailablePage on service_unavailable and retries bootstrap", () => {
      mockPathname = "/";
      const retryBootstrap = vi.fn().mockResolvedValue(undefined);
      const auth = makeAuthMock({
        status: "service_unavailable",
        retryBootstrap,
      });

      const { container } = mount(
        <AuthContext.Provider value={auth}>
          <AuthGuard>
            <div>HOME_CONTENT</div>
          </AuthGuard>
        </AuthContext.Provider>,
      );

      expect(container.textContent).not.toContain("HOME_CONTENT");
      expect(container.textContent).toContain("سرویس احراز هویت در دسترس نیست");
      const retryBtn = container.querySelector("button");
      expect(retryBtn?.textContent).toContain("تلاش مجدد");
      act(() => {
        retryBtn?.click();
      });
      expect(retryBootstrap).toHaveBeenCalledTimes(1);
    });

    it("denies access with Persian RTL card when active role is not in allowedRoles", () => {
      mockPathname = "/settings";
      const auth = makeAuthMock({
        status: "authenticated",
        user: AUTH_USER,
        activeTenant: { ...TENANT_A, role: "viewer" },
      });

      const { container } = mount(
        <AuthContext.Provider value={auth}>
          <AuthGuard>
            <div>SETTINGS_SECRET</div>
          </AuthGuard>
        </AuthContext.Provider>,
      );

      expect(container.textContent).not.toContain("SETTINGS_SECRET");
      expect(container.textContent).toContain("دسترسی غیرمجاز");
      const homeLink = container.querySelector('a[href="/"]');
      expect(homeLink).not.toBeNull();
    });
  });

  describe("SidebarNav", () => {
    it("filters nav items by active tenant role", () => {
      const viewerAuth = makeAuthMock({
        status: "authenticated",
        user: AUTH_USER,
        activeTenant: { ...TENANT_A, role: "viewer" },
      });
      const { container: viewerContainer } = mount(
        <AuthContext.Provider value={viewerAuth}>
          <SidebarNav />
        </AuthContext.Provider>,
      );
      expect(viewerContainer.querySelector('a[href="/settings"]')).toBeNull();
      expect(viewerContainer.querySelector('a[href="/integrations"]')).toBeNull();
      expect(viewerContainer.querySelector('a[href="/reports"]')).not.toBeNull();

      const editorAuth = makeAuthMock({
        status: "authenticated",
        user: AUTH_USER,
        activeTenant: { ...TENANT_A, role: "editor" },
      });
      const { container: editorContainer } = mount(
        <AuthContext.Provider value={editorAuth}>
          <SidebarNav />
        </AuthContext.Provider>,
      );
      expect(editorContainer.querySelector('a[href="/integrations"]')).not.toBeNull();
      expect(editorContainer.querySelector('a[href="/settings"]')).toBeNull();

      const ownerAuth = makeAuthMock({
        status: "authenticated",
        user: AUTH_USER,
        activeTenant: TENANT_A,
      });
      const { container: ownerContainer } = mount(
        <AuthContext.Provider value={ownerAuth}>
          <SidebarNav />
        </AuthContext.Provider>,
      );
      expect(ownerContainer.querySelector('a[href="/settings"]')).not.toBeNull();
      expect(ownerContainer.querySelector('a[href="/integrations"]')).not.toBeNull();
    });

    it("never shows demo offline label when isDemoModeAllowed() is false", () => {
      vi.spyOn(demoPolicy, "isDemoModeAllowed").mockReturnValue(false);
      const auth = makeAuthMock({ status: "unauthenticated" });
      const { container } = mount(
        <AuthContext.Provider value={auth}>
          <SidebarFooter />
        </AuthContext.Provider>,
      );
      expect(container.textContent).not.toContain("حالت نمایشی (آفلاین)");
    });
  });

  describe("TopBar", () => {
    it("displays user info, switches tenants and clears queryClient, and invokes logout/logoutAll", async () => {
      const switchTenant = vi.fn().mockResolvedValue(undefined);
      const logout = vi.fn().mockResolvedValue(undefined);
      const logoutAll = vi.fn().mockResolvedValue(undefined);
      const queryClient = new QueryClient();
      const clearSpy = vi.spyOn(queryClient, "clear");

      const auth = makeAuthMock({
        status: "authenticated",
        user: AUTH_USER,
        activeTenant: TENANT_A,
        memberships: [TENANT_A, TENANT_B],
        switchTenant,
        logout,
        logoutAll,
      });

      const { container } = mount(
        <AuthContext.Provider value={auth}>
          <TopBar onOpenMenu={vi.fn()} />
        </AuthContext.Provider>,
        queryClient,
      );

      const trigger = container.querySelector('button[aria-label="منوی کاربر"]');
      expect(trigger).not.toBeNull();

      act(() => {
        trigger?.dispatchEvent(
          new MouseEvent("pointerdown", { bubbles: true, button: 0, ctrlKey: false }),
        );
      });

      expect(document.body.textContent).toContain("علی رضایی");
      expect(document.body.textContent).toContain("ali@example.com");
      expect(document.body.textContent).toContain("فضای اول");
      expect(document.body.textContent).toContain("مالک");
      expect(document.body.querySelector('a[href="/invitations"]')).not.toBeNull();
      expect(document.body.querySelector('a[href="/change-password"]')).not.toBeNull();

      const menuItems = Array.from(document.body.querySelectorAll('[role="menuitem"]'));
      const switchItem = menuItems.find((el) => el.textContent?.includes("فضای دوم"));
      expect(switchItem).toBeDefined();
      await act(async () => {
        (switchItem as HTMLElement).click();
      });
      expect(switchTenant).toHaveBeenCalledWith("ten_2");
      expect(clearSpy).toHaveBeenCalled();

      // Re-open menu for logout
      act(() => {
        trigger?.dispatchEvent(
          new MouseEvent("pointerdown", { bubbles: true, button: 0, ctrlKey: false }),
        );
      });
      const logoutItem = Array.from(document.body.querySelectorAll('[role="menuitem"]')).find(
        (el) => el.textContent?.trim() === "خروج",
      );
      expect(logoutItem).toBeDefined();
      await act(async () => {
        (logoutItem as HTMLElement).click();
      });
      expect(logout).toHaveBeenCalledTimes(1);

      // Re-open menu for logoutAll
      act(() => {
        trigger?.dispatchEvent(
          new MouseEvent("pointerdown", { bubbles: true, button: 0, ctrlKey: false }),
        );
      });
      const logoutAllItem = Array.from(document.body.querySelectorAll('[role="menuitem"]')).find(
        (el) => el.textContent?.includes("خروج از همه نشست‌ها"),
      );
      expect(logoutAllItem).toBeDefined();
      await act(async () => {
        (logoutAllItem as HTMLElement).click();
      });
      expect(logoutAll).toHaveBeenCalledTimes(1);
    });
  });
});
