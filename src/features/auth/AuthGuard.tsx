import { useEffect, type ReactNode } from "react";
import { Link, useNavigate, useRouterState } from "@tanstack/react-router";
import { Loader2, ShieldAlert } from "lucide-react";
import { SectionCard } from "@/components/common/SectionCard";
import { Button } from "@/components/ui/button";
import { canAccessNavItem, findNavItem } from "@/config/navigation";
import { ServiceUnavailablePage } from "./ServiceUnavailablePage";
import { useAuth } from "./useAuth";

const PUBLIC_ROUTES = new Set(["/login", "/accept-invite"]);

export function AuthGuard({ children }: { children: ReactNode }) {
  const auth = useAuth();
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const navigate = useNavigate();

  const isPublic = PUBLIC_ROUTES.has(pathname);
  const isLoginRoute = pathname === "/login";
  const isChangePasswordRoute = pathname === "/change-password";

  const shouldRedirectAuthenticatedFromLogin = isLoginRoute && auth.status === "authenticated";
  const shouldRedirectToLogin = !isPublic && auth.status === "unauthenticated";
  const shouldRedirectMustChangePassword =
    auth.status === "authenticated" && auth.mustChangePassword && !isChangePasswordRoute;

  useEffect(() => {
    if (shouldRedirectAuthenticatedFromLogin) {
      const target = auth.mustChangePassword ? "/change-password" : "/";
      void navigate({ to: target, replace: true });
      return;
    }

    if (shouldRedirectToLogin && pathname !== "/login") {
      void navigate({
        to: "/login",
        search: { redirect: pathname },
        replace: true,
      });
      return;
    }

    if (shouldRedirectMustChangePassword) {
      void navigate({ to: "/change-password", replace: true });
    }
  }, [
    auth.mustChangePassword,
    navigate,
    pathname,
    shouldRedirectAuthenticatedFromLogin,
    shouldRedirectMustChangePassword,
    shouldRedirectToLogin,
  ]);

  if (isPublic) {
    if (shouldRedirectAuthenticatedFromLogin || shouldRedirectMustChangePassword) {
      return null;
    }
    return <>{children}</>;
  }

  if (auth.status === "loading") {
    return (
      <div
        className="flex min-h-[60vh] flex-col items-center justify-center gap-3 p-6 text-sm text-muted-foreground"
        role="status"
        aria-live="polite"
        dir="rtl"
      >
        <Loader2 className="size-6 animate-spin text-primary" aria-hidden />
        <span>در حال بررسی وضعیت نشست...</span>
      </div>
    );
  }

  if (auth.status === "service_unavailable") {
    return <ServiceUnavailablePage onRetry={() => void auth.retryBootstrap()} />;
  }

  if (shouldRedirectToLogin || shouldRedirectMustChangePassword) {
    return null;
  }

  const navItem = findNavItem(pathname);
  if (navItem && !canAccessNavItem(navItem, auth.activeTenant?.role)) {
    return (
      <div className="mx-auto flex min-h-[60vh] max-w-md items-center justify-center p-4" dir="rtl">
        <SectionCard
          className="w-full"
          title="دسترسی غیرمجاز"
          description="نقش کاربری شما در فضای کاری فعال، مجوز مشاهده این بخش را ندارد."
          actions={<ShieldAlert className="size-5 text-destructive" aria-hidden />}
        >
          <Button asChild className="w-full">
            <Link to="/">بازگشت به نمای کلی</Link>
          </Button>
        </SectionCard>
      </div>
    );
  }

  return <>{children}</>;
}
