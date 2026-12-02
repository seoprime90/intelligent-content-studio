import { Info } from "lucide-react";
import { PageHeader } from "@/components/common/PageHeader";
import { DemoBadge } from "@/components/common/DemoBadge";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { isDemoModeAllowed } from "@/features/auth/demoPolicy";
import { DEMO_ACTIVITY, DEMO_KPIS, DEMO_PROJECTS, DEMO_STAGE_COUNTS } from "@/mocks/overview";
import { EXTERNAL_SERVICES } from "@/mocks/services";
import { KpiGrid } from "./KpiGrid";
import { RecentProjectsTable } from "./RecentProjectsTable";
import { LifecycleDistribution } from "./LifecycleDistribution";
import { ActivityFeed } from "./ActivityFeed";
import { ServicesPanel } from "./ServicesPanel";

export function OverviewPage() {
  const allowDemo = isDemoModeAllowed();

  return (
    <>
      <PageHeader
        title="نمای کلی"
        description="وضعیت چرخه تولید محتوا، از برنامه‌ریزی کلمات کلیدی تا آمادگی انتشار."
        meta={allowDemo ? <DemoBadge /> : <StatusBadge tone="success">فضای کاری فعال</StatusBadge>}
      />
      {allowDemo ? (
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
      ) : (
        <SectionCard
          title="نمای کلی فضای کاری"
          description="خلاصه وضعیت عملیاتی و اتصال‌های فضای کاری شما"
        >
          <p className="text-sm leading-7 text-muted-foreground">
            شما با موفقیت وارد فضای کاری شده‌اید. معیارهای زنده تولید محتوا و وضعیت سرویس‌های متصل
            پس از فعال‌سازی گزارش‌گیری داشبورد در این بخش نمایش داده می‌شوند.
          </p>
        </SectionCard>
      )}
    </>
  );
}
