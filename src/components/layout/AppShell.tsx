import { useState, type ReactNode } from "react";
import { useRouterState } from "@tanstack/react-router";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { AuthGuard } from "@/features/auth/AuthGuard";
import { SidebarBrand, SidebarFooter, SidebarNav } from "./SidebarNav";
import { TopBar } from "./TopBar";

const MINIMAL_SHELL_ROUTES = new Set(["/login", "/accept-invite", "/change-password"]);

export function AppShell({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const pathname = useRouterState({ select: (s) => s.location.pathname });

  if (MINIMAL_SHELL_ROUTES.has(pathname)) {
    return (
      <div className="min-h-screen w-full bg-background">
        <main className="mx-auto w-full max-w-7xl px-4 py-6 md:px-6 md:py-8">
          <AuthGuard>{children}</AuthGuard>
        </main>
      </div>
    );
  }

  return (
    <div className="flex min-h-screen w-full">
      <aside className="sticky top-0 hidden h-screen w-64 shrink-0 flex-col bg-sidebar text-sidebar-foreground lg:flex">
        <SidebarBrand />
        <SidebarNav />
        <SidebarFooter />
      </aside>

      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent
          side="right"
          className="flex w-72 flex-col border-sidebar-border bg-sidebar p-0 text-sidebar-foreground"
        >
          <SheetTitle className="sr-only">ناوبری</SheetTitle>
          <SidebarBrand />
          <SidebarNav onNavigate={() => setOpen(false)} />
          <SidebarFooter />
        </SheetContent>
      </Sheet>

      <div className="flex min-w-0 flex-1 flex-col overflow-x-clip">
        <TopBar onOpenMenu={() => setOpen(true)} />
        <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 md:px-6 md:py-8">
          <AuthGuard>{children}</AuthGuard>
        </main>
      </div>
    </div>
  );
}
