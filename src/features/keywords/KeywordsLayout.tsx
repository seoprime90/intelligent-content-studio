import { Link, Outlet } from "@tanstack/react-router";
import { KEYWORD_SUBNAV } from "@/config/navigation";
import { SiteProvider } from "./SiteContext";
import { KiDataProvider } from "./ki/KiDataContext";

/** Module boundary: every /keywords/* route shares one active-site context. */
export function KeywordsLayout() {
  return (
    <SiteProvider>
      <KiDataProvider>
        <nav aria-label="بخش‌های هوشمندی کلمات کلیدی" className="mb-6 border-b">
          <ul className="-mb-px flex gap-1 overflow-x-auto">
            {KEYWORD_SUBNAV.map((i) => (
              <li key={i.to}>
                <Link
                  to={i.to}
                  activeOptions={{ exact: true }}
                  className="flex items-center gap-2 whitespace-nowrap border-b-2 border-transparent px-3 py-2.5 text-sm text-muted-foreground hover:text-foreground data-[status=active]:border-primary data-[status=active]:font-medium data-[status=active]:text-foreground"
                >
                  <i.icon className="size-4" aria-hidden />
                  {i.label}
                </Link>
              </li>
            ))}
          </ul>
        </nav>
        <Outlet />
      </KiDataProvider>
    </SiteProvider>
  );
}
