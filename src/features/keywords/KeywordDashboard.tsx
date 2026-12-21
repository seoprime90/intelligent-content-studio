import { useEffect, useRef, useState } from "react";
import { Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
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
  Sparkles,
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
import { icpeClient } from "@/lib/api/icpeClient";
import { DEMO_SITE_DASHBOARDS } from "@/mocks/keywordSites";
import { faDate, faNumber } from "@/lib/format";
import type {
  KeywordKpiKey,
  SiteOpportunity,
  SiteTrendPoint,
  SyncJobRecord,
} from "@/types/domain";
import { SiteHydrationGate, useSites } from "./SiteContext";
import { SiteSelector } from "./SiteSelector";
import { ConnectionIndicators } from "./ConnectionIndicators";
import { getSiteDashboard } from "./siteState";

const KPI_META: Record<KeywordKpiKey, { label: string; icon: LucideIcon; hint: string }> = {
  indexed_pages: {
    label: "صفحات ایندکس‌شده",
    icon: FileSearch,
    hint: "صفحاتی که در سایت منتشر و همگام‌سازی شده‌اند.",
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
    label: "هم‌پوشانی / کانبالیزیشن",
    icon: Link2,
    hint: "موارد رقابت چند صفحه روی یک کلمه کلیدی.",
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

const PROVIDER_LABELS: Record<string, string> = {
  wordpress: "WordPress",
  gsc: "Google Search Console",
  rankmath: "Rank Math",
  sync: "همگام‌سازی",
};

const SYNC_STATUS_META: Record<
  string,
  { label: string; tone: "success" | "warning" | "danger" | "info" | "neutral" }
> = {
  completed: { label: "تکمیل‌شده", tone: "success" },
  partial: { label: "تکمیل ناقص", tone: "warning" },
  failed: { label: "ناموفق", tone: "danger" },
  running: { label: "در حال اجرا", tone: "info" },
  queued: { label: "در صف", tone: "neutral" },
};

export type SyncOutcomeState =
  | { state: "running" }
  | { state: "done"; message: string; tone: "success" }
  | { state: "empty"; message: string; tone: "warning" }
  | { state: "partial"; message: string; tone: "warning" }
  | { state: "error"; message: string; tone: "danger" };

function formatProviderErrorSummary(job: SyncJobRecord): string {
  const errorEntries = (job.history ?? []).filter((h) => h.status === "error");
  if (errorEntries.length > 0) {
    return errorEntries
      .map((h) => {
        const label = PROVIDER_LABELS[h.provider] ?? h.provider;
        const detailErr =
          typeof h.details?.["error"] === "string" ? h.details["error"].trim() : "";
        return detailErr ? `${label}: ${detailErr}` : `${label}: خطا در همگام‌سازی`;
      })
      .join(" | ");
  }
  return job.errorMessage?.trim() || "همگام‌سازی بدون جزئیات تکمیلی ناموفق بود.";
}

export function summarizeSyncJob(job: SyncJobRecord): Exclude<SyncOutcomeState, { state: "running" }> {
  const history = job.history ?? [];
  if (job.status === "failed") {
    return {
      state: "error",
      tone: "danger",
      message: `همگام‌سازی ناموفق بود — ${formatProviderErrorSummary(job)}`,
    };
  }
  if (job.status === "partial") {
    const okProviders = history
      .filter((h) => h.status === "success")
      .map((h) => PROVIDER_LABELS[h.provider] ?? h.provider);
    const failedSummary = formatProviderErrorSummary(job);
    const okText = okProviders.length > 0 ? `موفق: ${okProviders.join("، ")} — ` : "";
    return {
      state: "partial",
      tone: "warning",
      message: `همگام‌سازی به‌صورت ناقص انجام شد (${okText}${failedSummary})`,
    };
  }
  if (job.itemsDiscovered === 0 && job.itemsUpserted === 0) {
    const gscWarning = history.find(
      (h) => h.provider === "gsc" && h.details?.["reason"] === "gsc_not_configured",
    );
    const wpWarning = history.find(
      (h) => h.provider === "wordpress" && h.details?.["reason"] === "wordpress_not_configured",
    );
    if (gscWarning && wpWarning) {
      return {
        state: "empty",
        tone: "warning",
        message: "هیچ اتصال فعالی برای WordPress یا Search Console پیکربندی نشده است.",
      };
    }
    return {
      state: "empty",
      tone: "warning",
      message:
        "همگام‌سازی انجام شد، اما هیچ رکوردی در بازه انتخاب‌شده دریافت نشد (پاسخ خالی از ارائه‌دهنده).",
    };
  }
  return {
    state: "done",
    tone: "success",
    message: `همگام‌سازی با موفقیت کامل شد (${faNumber(job.itemsUpserted)} مورد ذخیره شد)`,
  };
}

export function KeywordDashboard() {
  return (
    <SiteHydrationGate>
      <KeywordDashboardContent />
    </SiteHydrationGate>
  );
}

function KeywordDashboardContent() {
  const { mode, activeSite, markSynced, refreshSites } = useSites();
  const queryClient = useQueryClient();
  const demoData = getSiteDashboard(DEMO_SITE_DASHBOARDS, activeSite?.siteId ?? null);

  const liveDashQ = useQuery({
    queryKey: ["icpe", "dashboard", activeSite?.siteId],
    queryFn: () => icpeClient.getSiteDashboard(activeSite!.siteId),
    enabled: mode === "live" && Boolean(activeSite?.siteId),
  });

  const [kpiOpen, setKpiOpen] = useState<KeywordKpiKey | null>(null);
  const [sync, setSync] = useState<({ siteId: string } & SyncOutcomeState) | null>(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [analysisStatus, setAnalysisStatus] = useState<{
    tone: "success" | "error";
    message: string;
  } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);

  const runSync = async () => {
    if (!activeSite) return;
    const id = activeSite.siteId;
    setSync({ siteId: id, state: "running" });

    if (mode === "live") {
      try {
        const job = await icpeClient.triggerSync(id, "full_sync");
        await refreshSites();
        await queryClient.invalidateQueries({ queryKey: ["icpe"] });
        const summary = summarizeSyncJob(job);
        setSync({ siteId: id, ...summary });
      } catch (err) {
        setSync({
          siteId: id,
          state: "error",
          tone: "danger",
          message:
            err instanceof Error && err.message
              ? `خطا در همگام‌سازی با سرور: ${err.message}`
              : "خطا در همگام‌سازی با سرور",
        });
      }
      return;
    }

    timer.current = setTimeout(() => {
      markSynced(id, new Date().toISOString());
      setSync({
        siteId: id,
        state: "done",
        tone: "success",
        message: "شبیه‌سازی کامل شد — هیچ داده واقعی دریافت نشد",
      });
    }, 1200);
  };

  const runAnalysis = async () => {
    if (!activeSite || mode !== "live" || analyzing) return;
    setAnalyzing(true);
    setAnalysisStatus(null);
    try {
      const intentRes = await icpeClient.classifyIntents(activeSite.siteId);
      await icpeClient.autoCluster(activeSite.siteId);
      const analysisRes = await icpeClient.runAnalysis(activeSite.siteId);
      await queryClient.invalidateQueries({ queryKey: ["icpe"] });
      const totalFindings =
        (typeof analysisRes?.["cannibalization_issues"] === "number"
          ? analysisRes["cannibalization_issues"]
          : 0) +
        (typeof analysisRes?.["content_gaps"] === "number" ? analysisRes["content_gaps"] : 0) +
        (typeof analysisRes?.["weak_pages"] === "number" ? analysisRes["weak_pages"] : 0);
      const classified = intentRes?.classified ?? 0;
      setAnalysisStatus({
        tone: "success",
        message:
          classified === 0 && totalFindings === 0
            ? "تحلیل انجام شد، اما هنوز کلمه کلیدی یا صفحه همگام‌سازی‌شده‌ای برای تحلیل وجود ندارد. ابتدا همگام‌سازی سایت را اجرا کنید."
            : `تحلیل هوشمندی سئو با موفقیت انجام شد (${faNumber(classified)} قصد جستجو، ${faNumber(totalFindings)} نتیجه/فرصت جدید).`,
      });
    } catch (err) {
      setAnalysisStatus({
        tone: "error",
        message:
          err instanceof Error && err.message
            ? `خطا در تحلیل هوشمندی سئو: ${err.message}`
            : "خطا در اجرای تحلیل هوشمندی سئو. لطفاً وضعیت اتصال بک‌اند و مجوز دسترسی را بررسی کنید.",
      });
    } finally {
      setAnalyzing(false);
    }
  };

  const siteSync = sync && sync.siteId === activeSite?.siteId ? sync : null;

  const kpis: Record<KeywordKpiKey, number> | null =
    mode === "live"
      ? liveDashQ.data
        ? {
            indexed_pages: liveDashQ.data.kpis["indexed_pages"] ?? 0,
            keywords: liveDashQ.data.kpis["keywords"] ?? 0,
            clusters: liveDashQ.data.kpis["clusters"] ?? 0,
            content_opportunities: liveDashQ.data.kpis["content_opportunities"] ?? 0,
            update_opportunities: liveDashQ.data.kpis["update_opportunities"] ?? 0,
            internal_links: liveDashQ.data.kpis["cannibalization_issues"] ?? 0,
          }
        : null
      : (demoData?.kpis ?? null);

  const trend = mode === "live" ? (liveDashQ.data?.trend ?? []) : (demoData?.trend ?? []);

  return (
    <>
      <PageHeader
        title="هوشمندی کلمات کلیدی"
        description="نمای کلی سایت فعال: وضعیت اتصال، روند جستجو و مهم‌ترین فرصت‌ها."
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
            متصل به بک‌اند FastAPI و پایگاه داده PostgreSQL. همگام‌سازی و تحلیل‌های سئو روی داده‌های
            واقعی سایت انجام می‌شوند.
          </p>
          <SiteSelector />
        </div>
      ) : (
        <div className="mb-6 flex flex-col gap-3 rounded-xl border border-demo/30 bg-demo-soft p-4 sm:flex-row sm:items-center sm:justify-between">
          <p className="text-sm leading-7 text-demo">
            همه اعداد، اتصال‌ها و همگام‌سازی در این صفحه نمایشی‌اند و از هیچ سیستم واقعی بارگذاری
            نمی‌شوند.
          </p>
          <SiteSelector />
        </div>
      )}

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
                {mode === "demo" && <DemoBadge />}
                {mode === "live" && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => void runAnalysis()}
                    disabled={analyzing}
                    aria-busy={analyzing}
                  >
                    {analyzing ? (
                      <Loader2 className="size-4 animate-spin" />
                    ) : (
                      <Sparkles className="size-4" />
                    )}
                    تحلیل هوشمندی سئو
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => void runSync()}
                  disabled={siteSync?.state === "running"}
                >
                  {siteSync?.state === "running" ? (
                    <Loader2 className="size-4 animate-spin" />
                  ) : (
                    <RefreshCw className="size-4" />
                  )}
                  {mode === "live" ? "همگام‌سازی سایت" : "همگام‌سازی دستی (شبیه‌سازی)"}
                </Button>
              </>
            }
          >
            <ConnectionIndicators site={activeSite} mode={mode} />
            {analysisStatus && (
              <div
                role={analysisStatus.tone === "error" ? "alert" : "status"}
                className={
                  analysisStatus.tone === "error"
                    ? "mt-3 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive"
                    : "mt-3 rounded-lg border border-success/40 bg-success-soft px-3 py-2 text-xs text-foreground"
                }
              >
                {analysisStatus.message}
              </div>
            )}
            <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>
                آخرین همگام‌سازی: {activeSite.lastSyncAt ? faDate(activeSite.lastSyncAt) : "هرگز"}
              </span>
              <span role="status" aria-live="polite">
                {siteSync?.state === "running" && (
                  <StatusBadge tone="info">
                    {mode === "live" ? "در حال همگام‌سازی…" : "در حال شبیه‌سازی…"}
                  </StatusBadge>
                )}
                {siteSync && siteSync.state !== "running" && (
                  <StatusBadge tone={siteSync.tone}>{siteSync.message}</StatusBadge>
                )}
              </span>
            </div>
          </SectionCard>

          {!kpis ? (
            <EmptyState
              icon={FileSearch}
              title="هنوز داده‌ای برای این سایت وجود ندارد"
              description={
                mode === "live"
                  ? "اتصال‌های سایت را تنظیم کرده و «همگام‌سازی سایت» را اجرا کنید."
                  : "برای این سایت داده نمایشی تعریف نشده است. پس از اتصال واقعی به بک‌اند، داده‌ها اینجا نمایش داده می‌شوند."
              }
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
                        {mode === "demo" && <DemoBadge label="نمایشی" />}
                      </div>
                      <p className="mt-4 text-sm text-muted-foreground">{m.label}</p>
                      <p className="mt-1 text-2xl font-bold">{faNumber(kpis[k])}</p>
                    </button>
                  );
                })}
              </div>

              {trend.length > 0 && <TrendCard trend={trend} isDemo={mode === "demo"} />}

              <div className="grid gap-5 lg:grid-cols-2">
                <SectionCard
                  title="فرصت‌های مهم"
                  actions={mode === "demo" ? <DemoBadge /> : undefined}
                >
                  {mode === "live" ? (
                    (liveDashQ.data?.topOpportunities.length ?? 0) === 0 ? (
                      <p className="text-sm text-muted-foreground">
                        فرصتی ثبت نشده است. «تحلیل هوشمندی سئو» را اجرا کنید.
                      </p>
                    ) : (
                      <ul className="divide-y">
                        {liveDashQ.data!.topOpportunities.map((o) => (
                          <li
                            key={o.id}
                            className="flex items-start justify-between gap-3 py-3 first:pt-0 last:pb-0"
                          >
                            <div>
                              <p className="text-sm font-medium">{o.title}</p>
                              <p className="mt-0.5 text-xs text-muted-foreground">{o.rationale}</p>
                            </div>
                            <StatusBadge
                              tone={
                                o.approvalStatus === "approved"
                                  ? "success"
                                  : o.approvalStatus === "rejected"
                                    ? "danger"
                                    : "warning"
                              }
                            >
                              {o.approvalStatus === "approved"
                                ? "تأییدشده"
                                : o.approvalStatus === "rejected"
                                  ? "ردشده"
                                  : "در انتظار تأیید"}
                            </StatusBadge>
                          </li>
                        ))}
                      </ul>
                    )
                  ) : !demoData || demoData.opportunities.length === 0 ? (
                    <p className="text-sm text-muted-foreground">
                      فرصتی برای این سایت ثبت نشده است.
                    </p>
                  ) : (
                    <ul className="divide-y">
                      {demoData.opportunities.map((o) => (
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

                <SectionCard
                  title={mode === "live" ? "تاریخچه همگام‌سازی‌های اخیر" : "فعالیت‌های اخیر سایت"}
                  actions={mode === "demo" ? <DemoBadge /> : undefined}
                >
                  {mode === "live" ? (
                    (liveDashQ.data?.recentSyncs.length ?? 0) === 0 ? (
                      <p className="text-sm text-muted-foreground">
                        هنوز همگام‌سازی انجام نشده است.
                      </p>
                    ) : (
                      <ul className="space-y-3">
                        {liveDashQ.data!.recentSyncs.map((j) => {
                          const meta = SYNC_STATUS_META[j.status] ?? {
                            label: j.status,
                            tone: "neutral" as const,
                          };
                          return (
                            <li key={j.id} className="flex items-start justify-between gap-3">
                              <div className="min-w-0 space-y-1">
                                <div className="flex flex-wrap items-center gap-2">
                                  <p className="text-sm font-medium">
                                    {j.jobType} ({faNumber(j.itemsUpserted)} مورد)
                                  </p>
                                  <StatusBadge tone={meta.tone}>{meta.label}</StatusBadge>
                                </div>
                                {j.errorMessage && (
                                  <p className="break-words text-xs text-destructive">
                                    {j.errorMessage}
                                  </p>
                                )}
                              </div>
                              <time
                                className="shrink-0 text-xs text-muted-foreground"
                                dateTime={j.createdAt}
                              >
                                {faDate(j.createdAt)}
                              </time>
                            </li>
                          );
                        })}
                      </ul>
                    )
                  ) : !demoData || demoData.activity.length === 0 ? (
                    <p className="text-sm text-muted-foreground">
                      فعالیتی برای این سایت ثبت نشده است.
                    </p>
                  ) : (
                    <ul className="space-y-3">
                      {demoData.activity.map((a) => (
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
                      <p className="text-3xl font-bold">{faNumber(kpis[kpiOpen])}</p>
                      <p className="text-sm text-muted-foreground">{activeSite.name}</p>
                      {mode === "demo" && <DemoBadge className="w-fit" />}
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

function TrendCard({ trend, isDemo }: { trend: SiteTrendPoint[]; isDemo: boolean }) {
  const [metric, setMetric] = useState<Metric>("clicks");
  const m = METRICS[metric];
  const config = { [metric]: { label: m.label, color: m.color } } satisfies ChartConfig;
  return (
    <SectionCard
      title="روند جستجو"
      description={metric === "position" ? "عدد کمتر یعنی رتبه بهتر" : "داده Search Console"}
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
          {isDemo && <DemoBadge />}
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
