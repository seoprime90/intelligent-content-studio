import { useContext } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Database, HardDrive, Info, RefreshCw, Server, Sparkles } from "lucide-react";
import { DemoBadge } from "@/components/common/DemoBadge";
import { PageHeader } from "@/components/common/PageHeader";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { LIFECYCLE, type StatusTone } from "@/config/lifecycle";
import { AuthContext } from "@/features/auth/AuthContext";
import { isDemoModeAllowed, shouldUseDemoMode } from "@/features/auth/demoPolicy";
import { useHydrated } from "@/hooks/use-hydrated";
import { icpeClient } from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";
import { DEMO_ACTIVITY, DEMO_KPIS, DEMO_PROJECTS, DEMO_STAGE_COUNTS } from "@/mocks/overview";
import { EXTERNAL_SERVICES } from "@/mocks/services";
import type { LifecycleStage } from "@/types/domain";
import type {
  OverviewActivityItemDto,
  OverviewKpisDto,
  OverviewRecentProjectDto,
  OverviewReportDto,
  OverviewServiceHealthDto,
  ServiceHealthStatus,
} from "@/types/reports";
import { ActivityFeed } from "./ActivityFeed";
import { KpiGrid } from "./KpiGrid";
import { LifecycleDistribution } from "./LifecycleDistribution";
import { RecentProjectsTable } from "./RecentProjectsTable";
import { ServicesPanel } from "./ServicesPanel";

const HEALTH_STATUS_META: Record<ServiceHealthStatus, { label: string; tone: StatusTone }> = {
  ok: { label: "متصل", tone: "success" },
  degraded: { label: "اختلال جزئی", tone: "warning" },
  not_configured: { label: "پیکربندی‌نشده", tone: "neutral" },
};

const STAGE_LABELS: Record<string, { label: string; tone: StatusTone; chart: string }> = {
  ...LIFECYCLE,
  briefing: { label: "تدوین بریف", tone: "info", chart: "bg-chart-4" },
  archived: { label: "بایگانی‌شده", tone: "neutral", chart: "bg-muted-foreground" },
  failed: { label: "نیازمند بررسی", tone: "danger", chart: "bg-destructive" },
};

const STAGE_CHART_FALLBACKS = [
  "bg-chart-1",
  "bg-chart-2",
  "bg-chart-3",
  "bg-chart-4",
  "bg-chart-5",
  "bg-chart-6",
];

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "۰ بایت";
  const units = ["بایت", "کیلوبایت", "مگابایت", "گیگابایت"];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  const rounded = idx === 0 ? Math.round(value) : Math.round(value * 10) / 10;
  return `${faNumber(rounded)} ${units[idx]}`;
}

function getStageMeta(
  stage: string,
  index: number,
): { label: string; tone: StatusTone; chart: string } {
  const known = STAGE_LABELS[stage as LifecycleStage | string];
  if (known) return known;
  return {
    label: stage,
    tone: "neutral",
    chart: STAGE_CHART_FALLBACKS[index % STAGE_CHART_FALLBACKS.length] ?? "bg-chart-1",
  };
}

function LiveKpiCards({ kpis }: { kpis: OverviewKpisDto }) {
  const cards = [
    {
      id: "projects",
      label: "پروژه‌های محتوا",
      value: faNumber(kpis.total_projects),
      hint: "کل پروژه‌های ثبت‌شده در فضای کاری",
    },
    {
      id: "articles",
      label: "مقالات تولیدشده",
      value: faNumber(kpis.articles_generated),
      hint: `${faNumber(kpis.articles_approved)} مقاله تأییدشده`,
    },
    {
      id: "wp",
      label: "پیش‌نویس‌های وردپرس",
      value: faNumber(kpis.wp_drafts_synced),
      hint: `${faNumber(kpis.wp_drafts_attention)} مورد نیازمند توجه`,
    },
    {
      id: "media",
      label: "حجم رسانه فعال",
      value: formatBytes(kpis.media_bytes_used),
      hint: `${faNumber(kpis.media_assets_active)} فایل از سهمیه ${formatBytes(kpis.media_quota_bytes)}`,
    },
  ];

  return (
    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4" data-testid="live-kpi-grid">
      {cards.map((card) => (
        <article key={card.id} className="rounded-xl border bg-card p-5 shadow-card">
          <h3 className="text-sm text-muted-foreground">{card.label}</h3>
          <p className="mt-3 text-3xl font-bold tabular">{card.value}</p>
          <p className="mt-2 text-xs text-muted-foreground">{card.hint}</p>
        </article>
      ))}
    </div>
  );
}

function LiveRecentProjects({ projects }: { projects: OverviewRecentProjectDto[] }) {
  return (
    <SectionCard
      title="پروژه‌های اخیر"
      description="آخرین پروژه‌های محتوایی به‌روزشده"
      bodyClassName="p-0"
    >
      {projects.length === 0 ? (
        <p className="px-5 py-8 text-center text-sm text-muted-foreground">
          هنوز پروژه‌ای در این فضای کاری ثبت نشده است.
        </p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="text-start">عنوان پروژه</TableHead>
              <TableHead className="text-start">وضعیت</TableHead>
              <TableHead className="hidden text-start sm:table-cell">شناسه سایت</TableHead>
              <TableHead className="hidden text-start lg:table-cell">آخرین تغییر</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {projects.map((p, idx) => {
              const stage = getStageMeta(p.status, idx);
              return (
                <TableRow key={p.id}>
                  <TableCell className="py-3 font-medium">{p.title}</TableCell>
                  <TableCell>
                    <StatusBadge tone={stage.tone}>{stage.label}</StatusBadge>
                  </TableCell>
                  <TableCell className="hidden font-mono text-xs text-muted-foreground sm:table-cell">
                    {p.site_id}
                  </TableCell>
                  <TableCell className="hidden text-xs text-muted-foreground lg:table-cell">
                    {faDate(p.updated_at)}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      )}
    </SectionCard>
  );
}

function LiveLifecycleDistribution({ stages }: { stages: OverviewKpisDto["projects_by_stage"] }) {
  const total = stages.reduce((sum, item) => sum + item.count, 0);

  return (
    <SectionCard title="توزیع مراحل پروژه" description={`${faNumber(total)} پروژه در مراحل مختلف`}>
      {stages.length === 0 || total === 0 ? (
        <p className="py-6 text-center text-sm text-muted-foreground">
          داده‌ای برای توزیع مراحل موجود نیست.
        </p>
      ) : (
        <>
          <div
            className="flex h-3 w-full overflow-hidden rounded-full bg-muted"
            role="img"
            aria-label="نمودار توزیع مراحل"
          >
            {stages.map((item, idx) => {
              const meta = getStageMeta(item.stage, idx);
              return (
                <div
                  key={item.stage}
                  className={meta.chart}
                  style={{ width: `${(item.count / total) * 100}%` }}
                />
              );
            })}
          </div>
          <ul className="mt-5 space-y-3">
            {stages.map((item, idx) => {
              const meta = getStageMeta(item.stage, idx);
              return (
                <li key={item.stage} className="flex items-center gap-3 text-sm">
                  <span className={`size-2.5 rounded-sm ${meta.chart}`} aria-hidden />
                  <span className="flex-1">{meta.label}</span>
                  <span className="tabular font-medium">{faNumber(item.count)}</span>
                  <span className="w-10 text-end text-xs tabular text-muted-foreground">
                    {faNumber(Math.round((item.count / total) * 100))}٪
                  </span>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </SectionCard>
  );
}

function LiveActivityFeed({ items }: { items: OverviewActivityItemDto[] }) {
  return (
    <SectionCard title="فعالیت‌های اخیر">
      {items.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted-foreground">
          هنوز رویداد فعالی ثبت نشده است.
        </p>
      ) : (
        <ol className="relative space-y-5 border-s ps-5">
          {items.map((item) => (
            <li key={item.id} className="relative">
              <span
                className="absolute -start-[25px] top-1.5 size-2.5 rounded-full border-2 border-card bg-primary"
                aria-hidden
              />
              <p className="text-sm leading-6">
                <span className="font-medium">{item.actor ?? "سیستم"}</span>{" "}
                <span>{item.event_type}</span>:{" "}
                <span className="text-muted-foreground">«{item.target}»</span>
              </p>
              <time dateTime={item.created_at} className="text-xs text-muted-foreground">
                {faDate(item.created_at)}
              </time>
            </li>
          ))}
        </ol>
      )}
    </SectionCard>
  );
}

function LiveServicesHealth({ health }: { health: OverviewServiceHealthDto }) {
  const services = [
    {
      id: "postgresql",
      name: "PostgreSQL",
      description: "پایگاه داده چندمستأجری با RLS",
      icon: Database,
      status: HEALTH_STATUS_META[health.postgresql],
    },
    {
      id: "redis",
      name: "Redis",
      description: "صف کارهای پس‌زمینه و کش نشست",
      icon: Server,
      status: HEALTH_STATUS_META[health.redis],
    },
    {
      id: "minio",
      name: "MinIO",
      description: "ذخیره‌سازی فایل‌ها و تصاویر",
      icon: HardDrive,
      status: HEALTH_STATUS_META[health.minio],
    },
    {
      id: "ai",
      name: "ارائه‌دهندگان هوش مصنوعی",
      description: `${faNumber(health.ai_providers_configured)} ارائه‌دهنده پیکربندی‌شده`,
      icon: Sparkles,
      status:
        health.ai_providers_configured > 0
          ? { label: "فعال", tone: "success" as StatusTone }
          : { label: "پیکربندی‌نشده", tone: "neutral" as StatusTone },
    },
  ];

  return (
    <SectionCard
      title="سلامت سرویس‌های پلتفرم"
      description="وضعیت اتصال زیرساخت و ارائه‌دهندگان هوش مصنوعی"
      bodyClassName="p-0"
    >
      <ul className="grid divide-y sm:grid-cols-2 sm:gap-px sm:divide-y-0 sm:bg-border">
        {services.map((s) => {
          const Icon = s.icon;
          return (
            <li key={s.id} className="flex items-center gap-3 bg-card px-5 py-3">
              <span className="grid size-8 shrink-0 place-items-center rounded-md bg-muted text-muted-foreground">
                <Icon className="size-4" aria-hidden />
              </span>
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium">{s.name}</p>
                <p className="truncate text-xs text-muted-foreground">{s.description}</p>
              </div>
              <StatusBadge tone={s.status.tone}>{s.status.label}</StatusBadge>
            </li>
          );
        })}
      </ul>
    </SectionCard>
  );
}

function LiveOverviewContent({ report }: { report: OverviewReportDto }) {
  return (
    <div className="space-y-6">
      <LiveKpiCards kpis={report.kpis} />
      <div className="grid gap-6 xl:grid-cols-3">
        <div className="min-w-0 xl:col-span-2">
          <LiveRecentProjects projects={report.recent_projects} />
        </div>
        <LiveLifecycleDistribution stages={report.kpis.projects_by_stage} />
      </div>
      <div className="grid gap-6 xl:grid-cols-3">
        <LiveActivityFeed items={report.recent_activity} />
        <div className="min-w-0 xl:col-span-2">
          <LiveServicesHealth health={report.service_health} />
        </div>
      </div>
    </div>
  );
}

export function OverviewPage() {
  const hydrated = useHydrated();
  const auth = useContext(AuthContext);
  const useDemoMode = shouldUseDemoMode(auth?.status, isDemoModeAllowed());
  const isAuthReady = auth
    ? hydrated && auth.status === "authenticated" && !auth.mustChangePassword
    : false;

  const overviewQuery = useQuery({
    queryKey: ["icpe", "reports", "overview", auth?.activeTenant?.id ?? "none"],
    queryFn: () => icpeClient.getOverviewReport(),
    enabled: !useDemoMode && isAuthReady,
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  return (
    <>
      <PageHeader
        title="نمای کلی"
        description="وضعیت چرخه تولید محتوا، از برنامه‌ریزی کلمات کلیدی تا آمادگی انتشار."
        meta={
          useDemoMode ? (
            <DemoBadge />
          ) : isAuthReady ? (
            <StatusBadge tone="success">فضای کاری فعال</StatusBadge>
          ) : undefined
        }
      />
      {useDemoMode ? (
        <>
          <div
            role="note"
            className="mb-6 flex items-start gap-3 rounded-xl border border-demo/25 bg-demo-soft demo-stripes px-4 py-3 text-sm text-foreground"
          >
            <Info className="mt-0.5 size-4 shrink-0 text-demo" aria-hidden />
            <p className="leading-7">
              همه اعداد و فهرست‌های این صفحه <strong>داده نمایشی</strong> هستند و از هیچ سیستم
              زنده‌ای خوانده نمی‌شوند. بک‌اند و اتصال‌ها هنوز پیاده‌سازی نشده‌اند.
            </p>
          </div>
          <div className="space-y-6">
            <KpiGrid items={DEMO_KPIS} />
            <div className="grid gap-6 xl:grid-cols-3">
              <div className="min-w-0 xl:col-span-2">
                <RecentProjectsTable projects={DEMO_PROJECTS} />
              </div>
              <LifecycleDistribution counts={DEMO_STAGE_COUNTS} />
            </div>
            <div className="grid gap-6 xl:grid-cols-3">
              <ActivityFeed items={DEMO_ACTIVITY} />
              <div className="min-w-0 xl:col-span-2">
                <ServicesPanel services={EXTERNAL_SERVICES} />
              </div>
            </div>
          </div>
        </>
      ) : auth?.status === "loading" ? (
        <SectionCard title="در حال بررسی وضعیت نشست" description="لطفاً چند لحظه صبر کنید...">
          <p className="text-sm leading-7 text-muted-foreground">
            در حال بررسی وضعیت احراز هویت فضای کاری...
          </p>
        </SectionCard>
      ) : auth?.status === "service_unavailable" ? (
        <SectionCard
          title="سرویس احراز هویت در دسترس نیست"
          description="برقراری ارتباط با سرویس احراز هویت با خطا مواجه شد."
        >
          <p className="text-sm leading-7 text-destructive">
            سرویس احراز هویت در حال حاضر در دسترس نیست. لطفاً اتصال بک‌اند را بررسی کنید.
          </p>
        </SectionCard>
      ) : !isAuthReady ? (
        <SectionCard
          title="نمای کلی فضای کاری"
          description="خلاصه وضعیت عملیاتی و اتصال‌های فضای کاری شما"
        >
          <p className="text-sm leading-7 text-muted-foreground">
            برای مشاهده معیارهای زنده تولید محتوا و وضعیت سرویس‌های متصل، وارد فضای کاری شوید.
          </p>
        </SectionCard>
      ) : overviewQuery.isPending ? (
        <SectionCard
          title="در حال بارگذاری نمای کلی"
          description="در حال دریافت معیارهای زنده فضای کاری..."
        >
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {[1, 2, 3, 4].map((n) => (
              <div key={n} className="h-28 animate-pulse rounded-xl bg-muted" />
            ))}
          </div>
        </SectionCard>
      ) : overviewQuery.isError ? (
        <SectionCard
          title="خطا در دریافت نمای کلی"
          description="امکان دریافت گزارش زنده فضای کاری وجود نداشت."
          actions={
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void overviewQuery.refetch()}
            >
              <RefreshCw className="me-1.5 size-3.5" aria-hidden />
              تلاش مجدد
            </Button>
          }
        >
          <div className="flex items-center gap-2 text-sm text-destructive">
            <AlertCircle className="size-4 shrink-0" aria-hidden />
            <span>
              {overviewQuery.error instanceof Error
                ? overviewQuery.error.message
                : "خطای غیرمنتظره در ارتباط با سرور"}
            </span>
          </div>
        </SectionCard>
      ) : overviewQuery.data ? (
        <LiveOverviewContent report={overviewQuery.data} />
      ) : null}
    </>
  );
}
