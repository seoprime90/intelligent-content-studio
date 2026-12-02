import { Link } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { canAccessNavItem, NAV_ITEMS } from "@/config/navigation";
import { isDemoModeAllowed } from "@/features/auth/demoPolicy";
import { useAuth } from "@/features/auth/useAuth";
import { useHydrated } from "@/hooks/use-hydrated";
import { icpeClient } from "@/lib/api/icpeClient";

const groups = [
  { id: "main", label: "چرخه محتوا" },
  { id: "system", label: "سیستم" },
] as const;

export function SidebarNav({ onNavigate }: { onNavigate?: () => void }) {
  const auth = useAuth();
  const role = auth.activeTenant?.role;

  return (
    <nav aria-label="ناوبری اصلی" className="flex-1 space-y-6 overflow-y-auto px-3 py-4">
      {groups.map((g) => {
        const items = NAV_ITEMS.filter((i) => i.group === g.id && canAccessNavItem(i, role));
        if (items.length === 0) {
          return null;
        }
        return (
          <div key={g.id}>
            <p className="mb-2 px-3 text-[11px] font-medium tracking-wide text-sidebar-muted">
              {g.label}
            </p>
            <ul className="space-y-0.5">
              {items.map((item) => (
                <li key={item.to}>
                  <Link
                    to={item.to}
                    onClick={onNavigate}
                    activeOptions={{ exact: item.to === "/" }}
                    className="group flex items-center gap-3 rounded-lg px-3 py-2 text-sm text-sidebar-foreground/85 transition-colors hover:bg-sidebar-accent hover:text-sidebar-accent-foreground data-[status=active]:bg-sidebar-accent data-[status=active]:font-medium data-[status=active]:text-sidebar-accent-foreground"
                  >
                    <item.icon
                      className="size-4 shrink-0 text-sidebar-muted group-data-[status=active]:text-sidebar-primary"
                      aria-hidden
                    />
                    <span className="truncate">{item.label}</span>
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        );
      })}
    </nav>
  );
}

export function SidebarBrand() {
  return (
    <div className="flex h-16 items-center gap-3 border-b border-sidebar-border px-5">
      <div
        className="grid size-9 place-items-center rounded-lg bg-sidebar-primary font-bold text-sidebar-primary-foreground"
        aria-hidden
      >
        ICP
      </div>
      <div className="leading-tight">
        <p className="text-sm font-bold text-sidebar-accent-foreground">ICPE</p>
        <p className="text-[11px] text-sidebar-muted">موتور هوشمند تولید محتوا</p>
      </div>
    </div>
  );
}

export function SidebarFooter() {
  const hydrated = useHydrated();
  const auth = useAuth();
  const healthQ = useQuery({
    queryKey: ["icpe", "health"],
    queryFn: () => icpeClient.health(),
    enabled: hydrated,
    retry: false,
    staleTime: 20_000,
    refetchOnWindowFocus: false,
  });
  const isLive = hydrated && healthQ.isSuccess && healthQ.data?.database === "ok";
  const demoAllowed = isDemoModeAllowed();

  const statusText =
    auth.status === "authenticated"
      ? isLive
        ? "متصل به FastAPI (زنده)"
        : "نشست احراز هویت فعال"
      : demoAllowed
        ? "حالت نمایشی (آفلاین)"
        : "عدم اتصال به سرور";

  return (
    <div className="border-t border-sidebar-border p-4 text-[11px] leading-6 text-sidebar-muted">
      <p>هوشمندی سئو · پایه FastAPI</p>
      <p>{statusText}</p>
    </div>
  );
}
