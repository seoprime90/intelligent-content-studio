import { useContext, useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Download, Info, RefreshCw } from "lucide-react";
import { DemoBadge } from "@/components/common/DemoBadge";
import { PageHeader } from "@/components/common/PageHeader";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { AuthContext } from "@/features/auth/AuthContext";
import { isDemoModeAllowed, shouldUseDemoMode } from "@/features/auth/demoPolicy";
import { useHydrated } from "@/hooks/use-hydrated";
import { icpeClient } from "@/lib/api/icpeClient";
import { DEMO_SITES } from "@/mocks/keywordSites";
import { DEMO_AI_COSTS_REPORT, DEMO_PRODUCTION_REPORT, DEMO_SEARCH_REPORT } from "@/mocks/reports";
import type { ReportExportFormat, ReportExportType } from "@/types/reports";
import { AiCostsReportTab } from "./AiCostsReportTab";
import { serializeDemoReportCsv } from "./demoCsvExport";
import { ProductionReportTab } from "./ProductionReportTab";
import { SearchReportTab } from "./SearchReportTab";

function toIsoDate(date: Date): string {
  return date.toISOString().slice(0, 10);
}

function getDefaultDateRange(): { from: string; to: string } {
  const now = new Date();
  const past = new Date(now);
  past.setDate(past.getDate() - 30);
  return { from: toIsoDate(past), to: toIsoDate(now) };
}

function triggerBrowserDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function ReportsPage() {
  const hydrated = useHydrated();
  const auth = useContext(AuthContext);
  const useDemoMode = shouldUseDemoMode(auth?.status, isDemoModeAllowed());
  const isAuthReady = auth
    ? hydrated && auth.status === "authenticated" && !auth.mustChangePassword
    : false;
  const role = auth?.activeTenant?.role;
  const canViewAiCosts = role === "owner" || role === "admin";

  const defaults = useMemo(() => getDefaultDateRange(), []);
  const [dateFrom, setDateFrom] = useState(defaults.from);
  const [dateTo, setDateTo] = useState(defaults.to);
  const [siteId, setSiteId] = useState("");
  const [activeTab, setActiveTab] = useState<ReportExportType>("production");
  const [exportingFormat, setExportingFormat] = useState<ReportExportFormat | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);

  const effectiveTab: ReportExportType =
    activeTab === "ai_cost" && !canViewAiCosts ? "production" : activeTab;

  useEffect(() => {
    if (activeTab === "ai_cost" && !canViewAiCosts) {
      setActiveTab("production");
    }
  }, [activeTab, canViewAiCosts]);

  const tenantKey = auth?.activeTenant?.id ?? "none";

  const sitesQuery = useQuery({
    queryKey: ["icpe", "sites", tenantKey],
    queryFn: () => icpeClient.listSites(),
    enabled: !useDemoMode && isAuthReady,
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const siteOptions = useMemo(() => {
    if (useDemoMode) {
      return DEMO_SITES.map((s) => ({ id: s.siteId, label: s.name }));
    }
    return (sitesQuery.data ?? []).map((s) => ({ id: s.siteId, label: s.name }));
  }, [useDemoMode, sitesQuery.data]);

  const filterParams = useMemo(
    () => ({
      date_from: dateFrom || undefined,
      date_to: dateTo || undefined,
      site_id: siteId || undefined,
    }),
    [dateFrom, dateTo, siteId],
  );

  const productionQuery = useQuery({
    queryKey: ["icpe", "reports", "production", tenantKey, filterParams],
    queryFn: () => icpeClient.getProductionReport(filterParams),
    enabled: !useDemoMode && isAuthReady && effectiveTab === "production",
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const searchQuery = useQuery({
    queryKey: ["icpe", "reports", "search", tenantKey, filterParams],
    queryFn: () => icpeClient.getSearchReport(filterParams),
    enabled: !useDemoMode && isAuthReady && effectiveTab === "search",
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const aiCostsQuery = useQuery({
    queryKey: ["icpe", "reports", "ai-costs", tenantKey, filterParams],
    queryFn: () => icpeClient.getAiCostsReport(filterParams),
    enabled: !useDemoMode && isAuthReady && canViewAiCosts && effectiveTab === "ai_cost",
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  async function handleExport(format: ReportExportFormat) {
    if (effectiveTab === "ai_cost" && !canViewAiCosts) {
      return;
    }
    setExportError(null);
    setExportingFormat(format);
    try {
      if (useDemoMode) {
        const content =
          format === "csv"
            ? serializeDemoReportCsv(effectiveTab, {
                production: DEMO_PRODUCTION_REPORT,
                search: DEMO_SEARCH_REPORT,
                ai_cost: DEMO_AI_COSTS_REPORT,
              })
            : JSON.stringify(
                effectiveTab === "production"
                  ? DEMO_PRODUCTION_REPORT
                  : effectiveTab === "search"
                    ? DEMO_SEARCH_REPORT
                    : DEMO_AI_COSTS_REPORT,
                null,
                2,
              );
        const blob = new Blob([content], {
          type: format === "csv" ? "text/csv;charset=utf-8" : "application/json",
        });
        triggerBrowserDownload(blob, `demo-${effectiveTab}.${format}`);
        return;
      }

      const result = await icpeClient.downloadReportExport({
        report_type: effectiveTab,
        format,
        ...filterParams,
      });
      triggerBrowserDownload(result.blob, result.filename);
    } catch (err) {
      setExportError(err instanceof Error ? err.message : "خطا در دریافت خروجی گزارش");
    } finally {
      setExportingFormat(null);
    }
  }

  function handleTabChange(value: string) {
    if (value === "ai_cost" && !canViewAiCosts) {
      return;
    }
    if (value === "production" || value === "search" || value === "ai_cost") {
      setActiveTab(value);
      setExportError(null);
    }
  }

  const activeLiveQuery =
    effectiveTab === "production"
      ? productionQuery
      : effectiveTab === "search"
        ? searchQuery
        : aiCostsQuery;

  return (
    <>
      <PageHeader
        title="گزارش‌ها"
        description="تحلیل بهره‌وری تولید محتوا، عملکرد جستجو و خروجی CSV/JSON."
        meta={
          useDemoMode ? (
            <DemoBadge />
          ) : isAuthReady ? (
            <StatusBadge tone="success">گزارش‌گیری زنده</StatusBadge>
          ) : undefined
        }
      />

      {useDemoMode && (
        <div
          role="note"
          className="mb-6 flex items-start gap-3 rounded-xl border border-demo/25 bg-demo-soft demo-stripes px-4 py-3 text-sm text-foreground"
        >
          <Info className="mt-0.5 size-4 shrink-0 text-demo" aria-hidden />
          <p className="leading-7">
            داده‌های این صفحه در حالت <strong>پیش‌نمایش نمایشی</strong> هستند و از سرور زنده خوانده
            نمی‌شوند.
          </p>
        </div>
      )}

      {auth?.status === "loading" ? (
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
      ) : !useDemoMode && !isAuthReady ? (
        <SectionCard
          title="گزارش‌های فضای کاری"
          description="مشاهده گزارش‌های تولید، جستجو و دریافت خروجی"
        >
          <p className="text-sm leading-7 text-muted-foreground">
            برای مشاهده گزارش‌های تحلیلی فضای کاری، وارد حساب کاربری خود شوید.
          </p>
        </SectionCard>
      ) : (
        <div className="space-y-6">
          <SectionCard
            title="فیلتر و خروجی گزارش"
            description="انتخاب بازه زمانی، سایت و دریافت فایل خروجی"
            actions={
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={exportingFormat !== null}
                  onClick={() => void handleExport("csv")}
                  data-testid="export-csv-btn"
                >
                  <Download className="me-1.5 size-3.5" aria-hidden />
                  {exportingFormat === "csv" ? "در حال دریافت..." : "خروجی CSV"}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={exportingFormat !== null}
                  onClick={() => void handleExport("json")}
                  data-testid="export-json-btn"
                >
                  <Download className="me-1.5 size-3.5" aria-hidden />
                  {exportingFormat === "json" ? "در حال دریافت..." : "خروجی JSON"}
                </Button>
              </div>
            }
          >
            <div className="grid gap-4 sm:grid-cols-3">
              <div className="space-y-1.5">
                <Label htmlFor="report-date-from">از تاریخ</Label>
                <Input
                  id="report-date-from"
                  type="date"
                  value={dateFrom}
                  onChange={(e) => setDateFrom(e.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="report-date-to">تا تاریخ</Label>
                <Input
                  id="report-date-to"
                  type="date"
                  value={dateTo}
                  onChange={(e) => setDateTo(e.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="report-site-filter">سایت</Label>
                <select
                  id="report-site-filter"
                  value={siteId}
                  onChange={(e) => setSiteId(e.target.value)}
                  className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <option value="">همه سایت‌ها</option>
                  {siteOptions.map((site) => (
                    <option key={site.id} value={site.id}>
                      {site.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            {exportError && (
              <p role="alert" className="mt-3 flex items-center gap-1.5 text-xs text-destructive">
                <AlertCircle className="size-3.5 shrink-0" aria-hidden />
                <span>{exportError}</span>
              </p>
            )}
          </SectionCard>

          <Tabs dir="rtl" value={effectiveTab} onValueChange={handleTabChange}>
            <TabsList>
              <TabsTrigger value="production" data-testid="tab-production">
                تولید محتوا
              </TabsTrigger>
              <TabsTrigger value="search" data-testid="tab-search">
                عملکرد جستجو
              </TabsTrigger>
              {canViewAiCosts && (
                <TabsTrigger value="ai_cost" data-testid="tab-ai-costs">
                  هزینه‌های هوش مصنوعی
                </TabsTrigger>
              )}
            </TabsList>

            <TabsContent value="production" className="mt-4">
              {useDemoMode ? (
                <ProductionReportTab report={DEMO_PRODUCTION_REPORT} isDemo />
              ) : productionQuery.isPending ? (
                <ReportLoadingCard />
              ) : productionQuery.isError ? (
                <ReportErrorCard
                  error={productionQuery.error}
                  onRetry={() => void activeLiveQuery.refetch()}
                />
              ) : productionQuery.data ? (
                <ProductionReportTab report={productionQuery.data} isDemo={false} />
              ) : null}
            </TabsContent>

            <TabsContent value="search" className="mt-4">
              {useDemoMode ? (
                <SearchReportTab report={DEMO_SEARCH_REPORT} isDemo />
              ) : searchQuery.isPending ? (
                <ReportLoadingCard />
              ) : searchQuery.isError ? (
                <ReportErrorCard
                  error={searchQuery.error}
                  onRetry={() => void activeLiveQuery.refetch()}
                />
              ) : searchQuery.data ? (
                <SearchReportTab report={searchQuery.data} isDemo={false} />
              ) : null}
            </TabsContent>

            {canViewAiCosts && (
              <TabsContent value="ai_cost" className="mt-4">
                {useDemoMode ? (
                  <AiCostsReportTab report={DEMO_AI_COSTS_REPORT} isDemo />
                ) : aiCostsQuery.isPending ? (
                  <ReportLoadingCard />
                ) : aiCostsQuery.isError ? (
                  <ReportErrorCard
                    error={aiCostsQuery.error}
                    onRetry={() => void activeLiveQuery.refetch()}
                  />
                ) : aiCostsQuery.data ? (
                  <AiCostsReportTab report={aiCostsQuery.data} isDemo={false} />
                ) : null}
              </TabsContent>
            )}
          </Tabs>
        </div>
      )}
    </>
  );
}

function ReportLoadingCard() {
  return (
    <SectionCard title="در حال بارگذاری گزارش" description="لطفاً چند لحظه صبر کنید...">
      <div className="grid gap-4 sm:grid-cols-3">
        {[1, 2, 3].map((n) => (
          <div key={n} className="h-24 animate-pulse rounded-xl bg-muted" />
        ))}
      </div>
    </SectionCard>
  );
}

function ReportErrorCard({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  return (
    <SectionCard
      title="خطا در دریافت گزارش"
      description="امکان دریافت اطلاعات گزارش از سرور وجود نداشت."
      actions={
        <Button type="button" variant="outline" size="sm" onClick={onRetry}>
          <RefreshCw className="me-1.5 size-3.5" aria-hidden />
          تلاش مجدد
        </Button>
      }
    >
      <div className="flex items-center gap-2 text-sm text-destructive">
        <AlertCircle className="size-4 shrink-0" aria-hidden />
        <span>{error instanceof Error ? error.message : "خطای غیرمنتظره در ارتباط با سرور"}</span>
      </div>
    </SectionCard>
  );
}
