import {
  LayoutDashboard,
  Search,
  FolderKanban,
  PenLine,
  Images,
  SearchCheck,
  Workflow,
  Plug,
  BarChart3,
  Settings,
  Globe,
  FileText,
  KeyRound,
  Target,
  Boxes,
  Sparkles,
  type LucideIcon,
} from "lucide-react";

export type NavRole = "owner" | "admin" | "editor" | "viewer";

export interface NavItem {
  to:
    | "/"
    | "/keywords"
    | "/projects"
    | "/production"
    | "/media"
    | "/seo"
    | "/workflows"
    | "/integrations"
    | "/reports"
    | "/settings";
  label: string;
  en: string;
  icon: LucideIcon;
  group: "main" | "system";
  allowedRoles?: ReadonlyArray<NavRole>;
}

export const NAV_ITEMS: NavItem[] = [
  { to: "/", label: "نمای کلی", en: "Overview", icon: LayoutDashboard, group: "main" },
  {
    to: "/keywords",
    label: "هوشمندی کلمات کلیدی",
    en: "Keyword Intelligence",
    icon: Search,
    group: "main",
  },
  {
    to: "/projects",
    label: "پروژه‌های محتوا",
    en: "Content Projects",
    icon: FolderKanban,
    group: "main",
  },
  {
    to: "/production",
    label: "تولید محتوا",
    en: "Content Production",
    icon: PenLine,
    group: "main",
  },
  { to: "/media", label: "رسانه و تصاویر", en: "Media Library", icon: Images, group: "main" },
  {
    to: "/seo",
    label: "سئو و آماده‌سازی انتشار",
    en: "SEO & Publishing Prep",
    icon: SearchCheck,
    group: "main",
  },
  { to: "/workflows", label: "گردش‌کارها", en: "Workflows", icon: Workflow, group: "system" },
  {
    to: "/integrations",
    label: "اتصال‌ها",
    en: "Integrations",
    icon: Plug,
    group: "system",
    allowedRoles: ["owner", "admin", "editor"],
  },
  { to: "/reports", label: "گزارش‌ها", en: "Reports", icon: BarChart3, group: "system" },
  {
    to: "/settings",
    label: "تنظیمات",
    en: "Settings",
    icon: Settings,
    group: "system",
    allowedRoles: ["owner", "admin"],
  },
];

/** Sub-pages inside Keyword Intelligence. Not shown in the main sidebar. */
export const KEYWORD_SUBNAV: {
  to:
    | "/keywords"
    | "/keywords/sites"
    | "/keywords/inventory"
    | "/keywords/database"
    | "/keywords/intent"
    | "/keywords/clusters"
    | "/keywords/opportunities";
  label: string;
  icon: LucideIcon;
}[] = [
  { to: "/keywords", label: "داشبورد", icon: LayoutDashboard },
  { to: "/keywords/sites", label: "مدیریت سایت‌ها", icon: Globe },
  { to: "/keywords/inventory", label: "فهرست محتوا", icon: FileText },
  { to: "/keywords/database", label: "کلمات کلیدی", icon: KeyRound },
  { to: "/keywords/intent", label: "هدف جستجو", icon: Target },
  { to: "/keywords/clusters", label: "خوشه‌بندی", icon: Boxes },
  { to: "/keywords/opportunities", label: "نگاشت و فرصت‌ها", icon: Sparkles },
];

export function findNavItem(pathname: string): NavItem | undefined {
  return (
    NAV_ITEMS.find((i) => i.to === pathname) ??
    NAV_ITEMS.find((i) => i.to !== "/" && pathname.startsWith(i.to))
  );
}

export function canAccessNavItem(
  item: Pick<NavItem, "allowedRoles">,
  role: string | null | undefined,
): boolean {
  if (!item.allowedRoles || item.allowedRoles.length === 0) {
    return true;
  }
  if (!role) {
    return false;
  }
  return (item.allowedRoles as ReadonlyArray<string>).includes(role);
}
