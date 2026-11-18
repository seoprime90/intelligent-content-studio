import { Link, useRouterState } from "@tanstack/react-router";
import { Bell, ChevronLeft, Menu, Search, UserRound } from "lucide-react";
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

export function TopBar({ onOpenMenu }: { onOpenMenu: () => void }) {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const current = findNavItem(pathname);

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
        <DropdownMenuContent align="end" className="w-56">
          <DropdownMenuLabel>
            <p className="text-sm">کاربر مهمان</p>
            <p className="text-xs font-normal text-muted-foreground">
              احراز هویت هنوز پیاده‌سازی نشده
            </p>
          </DropdownMenuLabel>
          <DropdownMenuSeparator />
          <DropdownMenuItem disabled>پروفایل (به‌زودی)</DropdownMenuItem>
          <DropdownMenuItem disabled>خروج (به‌زودی)</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </header>
  );
}
