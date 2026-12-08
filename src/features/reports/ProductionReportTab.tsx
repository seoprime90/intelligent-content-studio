import { Bar, BarChart, CartesianGrid, XAxis, YAxis } from "recharts";
import { DemoBadge } from "@/components/common/DemoBadge";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { faNumber } from "@/lib/format";
import type { ProductionReportDto } from "@/types/reports";

const PRODUCTION_CHART_CONFIG: ChartConfig = {
  briefs_created: { label: "بریف‌های ایجادشده", color: "var(--chart-4)" },
  articles_generated: { label: "مقالات تولیدشده", color: "var(--chart-1)" },
  wp_drafts_synced: { label: "پیش‌نویس‌های همگام‌شده", color: "var(--chart-2)" },
};

export function ProductionReportTab({
  report,
  isDemo,
}: {
  report: ProductionReportDto;
  isDemo: boolean;
}) {
  const { wp_delivery_summary: wp, throughput_series: series } = report;

  const summaryCards = [
    { id: "synced", label: "همگام‌سازی‌شده با وردپرس", value: wp.synced, tone: "success" as const },
    { id: "pending", label: "در صف ارسال", value: wp.pending, tone: "info" as const },
    {
      id: "attention",
      label: "نیازمند توجه",
      value: wp.requires_attention,
      tone: "warning" as const,
    },
    { id: "failed", label: "ناموفق", value: wp.failed, tone: "danger" as const },
  ];

  return (
    <div className="space-y-6" data-testid="production-report-tab">
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {summaryCards.map((card) => (
          <article key={card.id} className="rounded-xl border bg-card p-5 shadow-card">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm text-muted-foreground">{card.label}</h3>
              <StatusBadge tone={card.tone}>{faNumber(card.value)}</StatusBadge>
            </div>
            <p className="mt-3 text-3xl font-bold tabular">{faNumber(card.value)}</p>
          </article>
        ))}
      </div>

      <SectionCard
        title="روند روزانه تولید محتوا"
        description="تعداد بریف‌ها، مقالات تولیدشده و پیش‌نویس‌های همگام‌شده با وردپرس"
        actions={isDemo ? <DemoBadge /> : undefined}
      >
        {series.length === 0 ? (
          <p className="py-8 text-center text-sm text-muted-foreground">
            در بازه زمانی انتخاب‌شده داده‌ای برای تولید محتوا ثبت نشده است.
          </p>
        ) : (
          <div dir="ltr">
            <ChartContainer config={PRODUCTION_CHART_CONFIG} className="aspect-auto h-64 w-full">
              <BarChart data={series} margin={{ top: 8, bottom: 0 }}>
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
                <YAxis tickLine={false} axisLine={false} width={44} />
                <ChartTooltip content={<ChartTooltipContent />} />
                <Bar dataKey="briefs_created" fill="var(--color-briefs_created)" radius={4} />
                <Bar
                  dataKey="articles_generated"
                  fill="var(--color-articles_generated)"
                  radius={4}
                />
                <Bar dataKey="wp_drafts_synced" fill="var(--color-wp_drafts_synced)" radius={4} />
              </BarChart>
            </ChartContainer>
          </div>
        )}
      </SectionCard>

      <SectionCard
        title="جدول جزئیات بهره‌وری روزانه"
        description={`بازه گزارش: ${report.date_from} تا ${report.date_to}`}
        actions={isDemo ? <DemoBadge /> : undefined}
        bodyClassName="p-0"
      >
        {series.length === 0 ? (
          <p className="px-5 py-8 text-center text-sm text-muted-foreground">
            رکوردی در این بازه زمانی یافت نشد.
          </p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="text-start">تاریخ</TableHead>
                <TableHead className="text-start">بریف‌های ایجادشده</TableHead>
                <TableHead className="text-start">مقالات تولیدشده</TableHead>
                <TableHead className="text-start">پیش‌نویس‌های همگام‌شده</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {series.map((point) => (
                <TableRow key={point.date}>
                  <TableCell className="font-mono text-xs">{point.date}</TableCell>
                  <TableCell className="tabular">{faNumber(point.briefs_created)}</TableCell>
                  <TableCell className="tabular">{faNumber(point.articles_generated)}</TableCell>
                  <TableCell className="tabular">{faNumber(point.wp_drafts_synced)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </SectionCard>
    </div>
  );
}
