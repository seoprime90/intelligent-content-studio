import { useQueryClient } from "@tanstack/react-query";
import { Link, useRouterState } from "@tanstack/react-router";
import {
  Bell,
  Building2,
  Check,
  ChevronLeft,
  KeyRound,
  LogOut,
  MailPlus,
  Menu,
  Search,
  UserRound,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { findNavItem } from "@/config/navigation";
import { useAuth } from "@/features/auth/useAuth";

const ROLE_LABELS: Record<string, string> = {
  owner: "مالک",
  admin: "مدیر",
  editor: "ویرایشگر",
  viewer: "بیننده",
};

function formatRole(role: string): string {
  return ROLE_LABELS[role] ?? role;
}

export function TopBar({ onOpenMenu }: { onOpenMenu: () => void }) {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const current = findNavItem(pathname);
  const auth = useAuth();
  const queryClient = useQueryClient();

  const handleSwitchTenant = async (tenantId: string) => {
    if (tenantId === auth.activeTenant?.id) {
      return;
    }
    await auth.switchTenant(tenantId);
    queryClient.clear();
  };

  const handleLogout = async () => {
    await auth.logout();
    queryClient.clear();
  };

  const handleLogoutAll = async () => {
    await auth.logoutAll();
    queryClient.clear();
  };

  return (
    <header className="sticky top-0 z-20 flex h-16 items-center gap-3 border-b bg-card/90 px-4 backdrop-blur md:px-6">
      <Button
        variant="ghost"
        size="icon"
        className="lg:hidden"
        onClick={onOpenMenu}
        aria-label="باز کردن منو"
      >
        <Menu className="size-5" />
      </Button>

      <nav aria-label="مسیر صفحه" className="min-w-0 flex-1">
        <ol className="flex items-center gap-1.5 text-sm">
          <li className="hidden text-muted-foreground sm:block">
            <Link to="/" className="hover:text-foreground">
              ICPE
            </Link>
          </li>
          <li className="hidden text-muted-foreground sm:block" aria-hidden>
            <ChevronLeft className="size-4" />
          </li>
          <li className="truncate font-semibold" aria-current="page">
            {current?.label ?? "صفحه"}
          </li>
        </ol>
      </nav>

      <div className="relative hidden md:block md:w-72">
        <Search
          className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
          aria-hidden
        />
        <Input
          type="search"
          disabled
          placeholder="جستجوی سراسری (به‌زودی)"
          aria-label="جستجوی سراسری — هنوز فعال نیست"
          className="ps-9"
        />
      </div>

      <Button
        variant="ghost"
        size="icon"
        disabled
        aria-label="اعلان‌ها — هنوز فعال نیست"
        title="اعلان‌ها به‌زودی"
      >
        <Bell className="size-5" />
      </Button>

      <DropdownMenu dir="rtl">
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon" aria-label="منوی کاربر">
            <span className="grid size-8 place-items-center rounded-full bg-primary-soft text-primary">
              <UserRound className="size-4" />
            </span>
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-64">
          <DropdownMenuLabel className="space-y-1">
            <p className="truncate text-sm font-semibold">{auth.user?.display_name ?? "کاربر"}</p>
            {auth.user?.email && (
              <p className="truncate text-xs font-normal text-muted-foreground" dir="ltr">
                {auth.user.email}
              </p>
            )}
            {auth.activeTenant && (
              <div className="flex items-center justify-between gap-2 pt-1">
                <span className="truncate text-xs font-normal text-foreground">
                  {auth.activeTenant.name}
                </span>
                <Badge variant="secondary" className="shrink-0 text-[10px]">
                  {formatRole(auth.activeTenant.role)}
                </Badge>
              </div>
            )}
          </DropdownMenuLabel>

          {auth.memberships.length > 0 && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuLabel className="text-[11px] font-medium text-muted-foreground">
                تغییر فضای کاری
              </DropdownMenuLabel>
              {auth.memberships.map((m) => {
                const isActive = m.id === auth.activeTenant?.id;
                return (
                  <DropdownMenuItem
                    key={m.id}
                    onClick={() => void handleSwitchTenant(m.id)}
                    className="flex items-center justify-between gap-2"
                  >
                    <span className="flex min-w-0 items-center gap-2">
                      <Building2 className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                      <span className="truncate">{m.name}</span>
                    </span>
                    <span className="flex shrink-0 items-center gap-1">
                      <Badge variant="outline" className="text-[10px]">
                        {formatRole(m.role)}
                      </Badge>
                      {isActive && <Check className="size-3.5 text-primary" aria-hidden />}
                    </span>
                  </DropdownMenuItem>
                );
              })}
            </>
          )}

          <DropdownMenuSeparator />
          <DropdownMenuItem asChild>
            <Link to="/invitations" className="flex items-center gap-2">
              <MailPlus className="size-4 text-muted-foreground" aria-hidden />
              <span>دعوت‌نامه‌ها</span>
            </Link>
          </DropdownMenuItem>
          <DropdownMenuItem asChild>
            <Link to="/change-password" className="flex items-center gap-2">
              <KeyRound className="size-4 text-muted-foreground" aria-hidden />
              <span>تغییر رمز عبور</span>
            </Link>
          </DropdownMenuItem>

          <DropdownMenuSeparator />
          <DropdownMenuItem onClick={() => void handleLogout()} className="flex items-center gap-2">
            <LogOut className="size-4 text-muted-foreground" aria-hidden />
            <span>خروج</span>
          </DropdownMenuItem>
          <DropdownMenuItem
            onClick={() => void handleLogoutAll()}
            className="flex items-center gap-2 text-destructive focus:text-destructive"
          >
            <LogOut className="size-4" aria-hidden />
            <span>خروج از همه نشست‌ها</span>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </header>
  );
}
