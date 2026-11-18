import { useEffect, useRef, useState } from "react";
import { Link } from "@tanstack/react-router";
import {
  Boxes,
  FileSearch,
  FilePlus2,
  KeyRound,
  Link2,
  Loader2,
  RefreshCw,
  RefreshCcwDot,
  Globe,
  type LucideIcon,
} from "lucide-react";
import { CartesianGrid, Line, LineChart, XAxis, YAxis } from "recharts";
import { PageHeader } from "@/components/common/PageHeader";
import { DemoBadge } from "@/components/common/DemoBadge";
import { SectionCard } from "@/components/common/SectionCard";
import { EmptyState } from "@/components/common/EmptyState";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { DEMO_SITE_DASHBOARDS } from "@/mocks/keywordSites";
import { faDate, faNumber } from "@/lib/format";
import type { KeywordKpiKey, SiteOpportunity, SiteTrendPoint } from "@/types/domain";
import { useSites } from "./SiteContext";
import { SiteSelector } from "./SiteSelector";
import { ConnectionIndicators } from "./ConnectionIndicators";
import { getSiteDashboard } from "./siteState";

const KPI_META: Record<KeywordKpiKey, { label: string; icon: LucideIcon; hint: string }> = {
  indexed_pages: {
    label: "صفحات ایندکس‌شده",
    icon: FileSearch,
    hint: "صفحاتی که در نتایج جستجو حضور دارند.",
  },
  keywords: { label: "کلمات کلیدی", icon: KeyRound, hint: "کلمات کلیدی ردیابی‌شده برای این سایت." },
  clusters: { label: "خوشه‌ها", icon: Boxes, hint: "گروه‌بندی موضوعی کلمات کلیدی." },
  content_opportunities: {
    label: "فرصت محتوای جدید",
    icon: FilePlus2,
    hint: "کلماتی که صفحه هدف ندارند.",
  },
  update_opportunities: {
    label: "فرصت به‌روزرسانی",
    icon: RefreshCcwDot,
    hint: "صفحاتی با افت رتبه یا CTR پایین.",
  },
  internal_links: {
    label: "پیشنهاد پیوند داخلی",
    icon: Link2,
    hint: "پیوندهای داخلی در انتظار بررسی.",
  },
};

type Metric = "clicks" | "impressions" | "ctr" | "position";
const METRICS: Record<Metric, { label: string; color: string; fmt: (n: number) => string }> = {
  clicks: { label: "کلیک", color: "var(--chart-1)", fmt: faNumber },
  impressions: { label: "نمایش", color: "var(--chart-2)", fmt: faNumber },
  ctr: { label: "CTR", color: "var(--chart-3)", fmt: (n) => `${faNumber(n)}٪` },
  position: { label: "میانگین رتبه", color: "var(--chart-4)", fmt: faNumber },
};

const OPP_KIND: Record<SiteOpportunity["kind"], string> = {
  new_content: "محتوای جدید",
  update: "به‌روزرسانی",
  internal_link: "پیوند داخلی",
};
const IMPACT = {
  high: { label: "اثر بالا", tone: "danger" },
  medium: { label: "اثر متوسط", tone: "warning" },
  low: { label: "اثر کم", tone: "neutral" },
} as const;

export function KeywordDashboard() {
  const { activeSite, markSynced } = useSites();
  const data = getSiteDashboard(DEMO_SITE_DASHBOARDS, activeSite?.siteId ?? null);
  const [kpiOpen, setKpiOpen] = useState<KeywordKpiKey | null>(null);
  const [sync, setSync] = useState<{ siteId: string; state: "running" | "done" } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);

  const runSync = () => {
    if (!activeSite) return;
    const id = activeSite.siteId;
    setSync({ siteId: id, state: "running" });
    timer.current = setTimeout(() => {
      markSynced(id, new Date().toISOString());
      setSync({ siteId: id, state: "done" });
    }, 1200);
  };
  const siteSync = sync && sync.siteId === activeSite?.siteId ? sync.state : null;

  return (
    <>
      <PageHeader
        title="هوشمندی کلمات کلیدی"
        description="نمای کلی سایت فعال: وضعیت اتصال، روند جستجو و مهم‌ترین فرصت‌ها."
        meta={<DemoBadge />}
      />

      <div className="mb-6 flex flex-col gap-3 rounded-xl border border-demo/30 bg-demo-soft p-4 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-sm leading-7 text-demo">
          همه اعداد، اتصال‌ها و همگام‌سازی در این صفحه نمایشی‌اند و از هیچ سیستم واقعی بارگذاری
          نمی‌شوند.
        </p>
        <SiteSelector />
      </div>

      {!activeSite ? (
        <EmptyState
          icon={Globe}
          title="هیچ سایت فعالی وجود ندارد"
          description="برای دیدن داشبورد، یک سایت را در بخش مدیریت سایت‌ها فعال کنید."
        >
          <Button asChild>
            <Link to="/keywords/sites">مدیریت سایت‌ها</Link>
          </Button>
        </EmptyState>
      ) : (
        <div className="space-y-5">
          <SectionCard
            title={`وضعیت ${activeSite.name}`}
            description={activeSite.domain}
            actions={
              <>
                <DemoBadge />
                <Button
                  size="sm"
                  variant="outline"
                  onClick={runSync}
                  disabled={siteSync === "running"}
                >
                  {siteSync === "running" ? (
                    <Loader2 className="size-4 animate-spin" />
                  ) : (
                    <RefreshCw className="size-4" />
                  )}
                  همگام‌سازی دستی (شبیه‌سازی)
                </Button>
              </>
            }
          >
            <ConnectionIndicators site={activeSite} />
            <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>
                آخرین همگام‌سازی: {activeSite.lastSyncAt ? faDate(activeSite.lastSyncAt) : "هرگز"}
              </span>
              <span role="status" aria-live="polite">
                {siteSync === "running" && <StatusBadge tone="info">در حال شبیه‌سازی…</StatusBadge>}
                {siteSync === "done" && (
                  <StatusBadge tone="success">
                    شبیه‌سازی کامل شد — هیچ داده واقعی دریافت نشد
                  </StatusBadge>
                )}
              </span>
            </div>
          </SectionCard>

          {!data ? (
            <EmptyState
              icon={FileSearch}
              title="هنوز داده‌ای برای این سایت وجود ندارد"
              description="برای این سایت داده نمایشی تعریف نشده است. پس از اتصال واقعی به بک‌اند، داده‌ها اینجا نمایش داده می‌شوند."
            />
          ) : (
            <>
              <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                {(Object.keys(KPI_META) as KeywordKpiKey[]).map((k) => {
                  const m = KPI_META[k];
                  return (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setKpiOpen(k)}
                      className="rounded-xl border bg-card p-5 text-start shadow-card transition-colors hover:border-primary/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <div className="flex items-center justify-between">
                        <span className="grid size-9 place-items-center rounded-lg bg-primary-soft text-primary">
                          <m.icon className="size-4" aria-hidden />
                        </span>
                        <DemoBadge label="نمایشی" />
                      </div>
                      <p className="mt-4 text-sm text-muted-foreground">{m.label}</p>
                      <p className="mt-1 text-2xl font-bold">{faNumber(data.kpis[k])}</p>
                    </button>
                  );
                })}
              </div>

              <TrendCard trend={data.trend} />

              <div className="grid gap-5 lg:grid-cols-2">
                <SectionCard title="فرصت‌های مهم" actions={<DemoBadge />}>
                  {data.opportunities.length === 0 ? (
                    <p className="text-sm text-muted-foreground">
                      فرصتی برای این سایت ثبت نشده است.
                    </p>
                  ) : (
                    <ul className="divide-y">
                      {data.opportunities.map((o) => (
                        <li
                          key={o.id}
                          className="flex items-start justify-between gap-3 py-3 first:pt-0 last:pb-0"
                        >
                          <div>
                            <p className="text-sm font-medium">{o.keyword}</p>
                            <p className="mt-0.5 text-xs text-muted-foreground">
                              {OPP_KIND[o.kind]} · {o.detail}
                            </p>
                          </div>
                          <StatusBadge tone={IMPACT[o.impact].tone}>
                            {IMPACT[o.impact].label}
                          </StatusBadge>
                        </li>
                      ))}
                    </ul>
                  )}
                </SectionCard>
                <SectionCard title="فعالیت‌های اخیر سایت" actions={<DemoBadge />}>
                  {data.activity.length === 0 ? (
                    <p className="text-sm text-muted-foreground">
                      فعالیتی برای این سایت ثبت نشده است.
                    </p>
                  ) : (
                    <ul className="space-y-3">
                      {data.activity.map((a) => (
                        <li key={a.id} className="flex items-start justify-between gap-3">
                          <p className="text-sm">
                            {a.action}: <span className="font-medium">{a.target}</span>
                          </p>
                          <time className="shrink-0 text-xs text-muted-foreground" dateTime={a.at}>
                            {faDate(a.at)}
                          </time>
                        </li>
                      ))}
                    </ul>
                  )}
                </SectionCard>
              </div>

              <Dialog open={kpiOpen !== null} onOpenChange={(o) => !o && setKpiOpen(null)}>
                <DialogContent dir="rtl">
                  {kpiOpen && (
                    <>
                      <DialogHeader className="text-start">
                        <DialogTitle>{KPI_META[kpiOpen].label}</DialogTitle>
                        <DialogDescription>{KPI_META[kpiOpen].hint}</DialogDescription>
                      </DialogHeader>
                      <p className="text-3xl font-bold">{faNumber(data.kpis[kpiOpen])}</p>
                      <p className="text-sm text-muted-foreground">
                        {activeSite.name} · صفحه جزئیات این بخش هنوز ساخته نشده است.
                      </p>
                      <DemoBadge className="w-fit" />
                    </>
                  )}
                </DialogContent>
              </Dialog>
            </>
          )}
        </div>
      )}
    </>
  );
}

function TrendCard({ trend }: { trend: SiteTrendPoint[] }) {
  const [metric, setMetric] = useState<Metric>("clicks");
  const m = METRICS[metric];
  const config = { [metric]: { label: m.label, color: m.color } } satisfies ChartConfig;
  return (
    <SectionCard
      title="روند جستجو (۱۲ هفته)"
      description={metric === "position" ? "عدد کمتر یعنی رتبه بهتر" : "داده هفتگی"}
      actions={
        <>
          <ToggleGroup
            type="single"
            size="sm"
            variant="outline"
            value={metric}
            onValueChange={(v) => v && setMetric(v as Metric)}
            aria-label="انتخاب شاخص"
          >
            {(Object.keys(METRICS) as Metric[]).map((k) => (
              <ToggleGroupItem key={k} value={k}>
                {METRICS[k].label}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
          <DemoBadge />
        </>
      }
    >
      <div dir="ltr">
        <ChartContainer config={config} className="aspect-auto h-64 w-full">
          <LineChart data={trend} margin={{ left: 4, right: 12, top: 8 }}>
            <CartesianGrid vertical={false} />
            <XAxis
              dataKey="date"
              tickLine={false}
              axisLine={false}
              tickFormatter={(d: string) =>
                new Intl.DateTimeFormat("fa-IR", { month: "short", day: "numeric" }).format(
                  new Date(d),
                )
              }
            />
            <YAxis
              tickLine={false}
              axisLine={false}
              width={56}
              reversed={metric === "position"}
              tickFormatter={(n: number) => m.fmt(n)}
            />
            <ChartTooltip content={<ChartTooltipContent />} />
            <Line
              dataKey={metric}
              type="monotone"
              stroke={`var(--color-${metric})`}
              strokeWidth={2}
              dot={false}
            />
          </LineChart>
        </ChartContainer>
      </div>
    </SectionCard>
  );
}
