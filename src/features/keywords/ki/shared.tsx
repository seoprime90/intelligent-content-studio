import type { ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  Database,
  Globe,
} from "lucide-react";
import { PageHeader } from "@/components/common/PageHeader";
import { DemoBadge } from "@/components/common/DemoBadge";
import { EmptyState } from "@/components/common/EmptyState";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type { StatusTone } from "@/config/lifecycle";
import { faNumber } from "@/lib/format";
import type { SearchIntent } from "@/types/domain";
import { SiteHydrationGate, useSites } from "../SiteContext";
import { SiteSelector } from "../SiteSelector";
import { useKiWorkspace } from "./KiDataContext";
import type { SiteWorkspace } from "./kiReducers";
import type { SortDir } from "./tableQuery";

export const ALL = "__all";

export const INTENT_META: Record<SearchIntent, { label: string; tone: StatusTone }> = {
  informational: { label: "اطلاعاتی", tone: "info" },
  commercial: { label: "تحقیق تجاری", tone: "warning" },
  transactional: { label: "تراکنشی", tone: "success" },
  navigational: { label: "ناوبری", tone: "primary" },
};
export const INTENTS = Object.keys(INTENT_META) as SearchIntent[];

export function IntentBadge({ intent }: { intent: SearchIntent | null }) {
  if (!intent) return <span className="text-muted-foreground">—</span>;
  return <StatusBadge tone={INTENT_META[intent].tone}>{INTENT_META[intent].label}</StatusBadge>;
}

export function ConfidenceMeter({ value }: { value: number }) {
  const pct = Math.round(value * 100);
  return (
    <span className="inline-flex items-center gap-2" title={`اطمینان ${pct}٪ (نمایشی)`}>
      <span className="h-1.5 w-14 overflow-hidden rounded-full bg-muted" aria-hidden>
        <span className="block h-full rounded-full bg-primary" style={{ width: `${pct}%` }} />
      </span>
      <span className="text-xs tabular-nums">{faNumber(pct)}٪</span>
    </span>
  );
}

export function UnavailableValue({ reason }: { reason: string }) {
  return (
    <span className="text-xs text-muted-foreground" title={reason}>
      نامشخص
      <span className="sr-only"> — {reason}</span>
    </span>
  );
}

/** Header + site picker + live/demo notice + empty states shared by every KI page. */
export function KiPage({
  title,
  description,
  children,
}: {
  title: string;
  description: string;
  children: (ws: SiteWorkspace) => ReactNode;
}) {
  return (
    <SiteHydrationGate>
      <KiPageContent title={title} description={description}>
        {children}
      </KiPageContent>
    </SiteHydrationGate>
  );
}

function KiPageContent({
  title,
  description,
  children,
}: {
  title: string;
  description: string;
  children: (ws: SiteWorkspace) => ReactNode;
}) {
  const { mode, activeSite } = useSites();
  const { ws, isLoading } = useKiWorkspace();
  return (
    <>
      <PageHeader
        title={title}
        description={description}
        meta={
          mode === "live" ? (
            <StatusBadge tone="success">متصل به FastAPI</StatusBadge>
          ) : (
            <DemoBadge />
          )
        }
      />
      {mode === "live" ? (
        <div className="mb-6 flex flex-col gap-3 rounded-xl border border-success/30 bg-success-soft p-4 sm:flex-row sm:items-center sm:justify-between">
          <p className="text-sm leading-7 text-foreground">
            داده‌ها و تغییرات این صفحه به‌صورت زنده در بک‌اند FastAPI و پایگاه داده PostgreSQL ذخیره
            می‌شوند.
          </p>
          <SiteSelector />
        </div>
      ) : (
        <div className="mb-6 flex flex-col gap-3 rounded-xl border border-demo/30 bg-demo-soft p-4 sm:flex-row sm:items-center sm:justify-between">
          <p className="text-sm leading-7 text-demo">
            بک‌اند FastAPI در دسترس نیست؛ داده‌ها و تغییرات این صفحه نمایشی‌اند و فقط در همین نشست
            نگه داشته می‌شوند.
          </p>
          <SiteSelector />
        </div>
      )}
      {!activeSite ? (
        <EmptyState
          icon={Globe}
          title="هیچ سایت فعالی وجود ندارد"
          description="برای دیدن این بخش، یک سایت را در مدیریت سایت‌ها فعال یا اضافه کنید."
        >
          <Button asChild>
            <Link to="/keywords/sites">مدیریت سایت‌ها</Link>
          </Button>
        </EmptyState>
      ) : isLoading ? (
        <EmptyState
          icon={Database}
          title="در حال بارگذاری داده‌های سایت…"
          description="در حال دریافت اطلاعات از بک‌اند FastAPI."
        />
      ) : !ws ? (
        <EmptyState
          icon={Database}
          title="هنوز داده‌ای برای این سایت وجود ندارد"
          description={
            mode === "live"
              ? "برای دریافت صفحات و کلمات کلیدی، اتصال‌های سایت را تنظیم و همگام‌سازی را اجرا کنید."
              : "برای این سایت داده نمایشی تعریف نشده است."
          }
        />
      ) : (
        <div key={ws.siteId}>{children(ws)}</div>
      )}
    </>
  );
}

export function FilterSelect({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <Select dir="rtl" value={value} onValueChange={onChange}>
      <SelectTrigger className="h-9 w-full bg-card sm:w-40" aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>{label}: همه</SelectItem>
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

export function Toolbar({
  search,
  onSearch,
  placeholder,
  children,
  total,
  onClear,
}: {
  search: string;
  onSearch: (v: string) => void;
  placeholder: string;
  children?: ReactNode;
  total: number;
  onClear: () => void;
}) {
  return (
    <div className="mb-4 flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center">
      <Input
        value={search}
        onChange={(e) => onSearch(e.target.value)}
        placeholder={placeholder}
        aria-label="جستجو"
        className="h-9 bg-card sm:w-64"
      />
      {children}
      <Button variant="ghost" size="sm" onClick={onClear}>
        پاک کردن فیلترها
      </Button>
      <span className="text-xs text-muted-foreground sm:ms-auto" role="status" aria-live="polite">
        {faNumber(total)} نتیجه
      </span>
    </div>
  );
}

export function SortHeader<K extends string>({
  label,
  k,
  sort,
  onSort,
}: {
  label: string;
  k: K;
  sort: { key: K; dir: SortDir };
  onSort: (s: { key: K; dir: SortDir }) => void;
}) {
  const active = sort.key === k;
  const Icon = !active ? ArrowUpDown : sort.dir === "asc" ? ArrowUp : ArrowDown;
  return (
    <button
      type="button"
      className="inline-flex items-center gap-1 font-medium hover:text-foreground"
      aria-sort={active ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}
      onClick={() => onSort({ key: k, dir: active && sort.dir === "asc" ? "desc" : "asc" })}
    >
      {label}
      <Icon className="size-3.5" aria-hidden />
    </button>
  );
}

export function Pager({
  page,
  pageCount,
  pageSize,
  onPage,
  onPageSize,
}: {
  page: number;
  pageCount: number;
  pageSize: number;
  onPage: (p: number) => void;
  onPageSize: (n: number) => void;
}) {
  return (
    <div className="mt-4 flex flex-wrap items-center justify-between gap-3 text-sm">
      <div className="flex items-center gap-2">
        <span className="text-muted-foreground">تعداد در صفحه</span>
        <Select dir="rtl" value={String(pageSize)} onValueChange={(v) => onPageSize(Number(v))}>
          <SelectTrigger className="h-8 w-20 bg-card" aria-label="تعداد در صفحه">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {[10, 25, 50].map((n) => (
              <SelectItem key={n} value={String(n)}>
                {faNumber(n)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="flex items-center gap-2">
        <Button
          variant="outline"
          size="icon"
          className="size-8"
          disabled={page <= 1}
          onClick={() => onPage(page - 1)}
          aria-label="صفحه قبل"
        >
          <ChevronRight className="size-4" />
        </Button>
        <span className="tabular-nums">
          صفحه {faNumber(page)} از {faNumber(pageCount)}
        </span>
        <Button
          variant="outline"
          size="icon"
          className="size-8"
          disabled={page >= pageCount}
          onClick={() => onPage(page + 1)}
          aria-label="صفحه بعد"
        >
          <ChevronLeft className="size-4" />
        </Button>
      </div>
    </div>
  );
}

export function TableFrame({ children }: { children: ReactNode }) {
  return <div className="overflow-x-auto rounded-xl border bg-card shadow-card">{children}</div>;
}

export function DemoNotice({ text }: { text: string | null }) {
  return (
    <p role="status" aria-live="polite" className="min-h-5 text-xs text-demo">
      {text}
    </p>
  );
}
