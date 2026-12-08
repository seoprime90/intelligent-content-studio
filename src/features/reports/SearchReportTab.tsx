import { CartesianGrid, Line, LineChart, XAxis, YAxis } from "recharts";
import { DemoBadge } from "@/components/common/DemoBadge";
import { SectionCard } from "@/components/common/SectionCard";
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
import type { SearchReportDto } from "@/types/reports";

const SEARCH_CHART_CONFIG: ChartConfig = {
  clicks: { label: "کلیک‌ها", color: "var(--chart-1)" },
  impressions: { label: "نمایش‌ها", color: "var(--chart-3)" },
};

function formatPercent(ratio: number): string {
  const pct = Math.round(ratio * 1000) / 10;
  return `${faNumber(pct)}٪`;
}

export function SearchReportTab({ report, isDemo }: { report: SearchReportDto; isDemo: boolean }) {
  const { totals, daily_series, top_pages, top_queries } = report;

  const summaryCards = [
    { id: "clicks", label: "مجموع کلیک‌ها", value: faNumber(totals.clicks) },
    { id: "impressions", label: "مجموع نمایش‌ها", value: faNumber(totals.impressions) },
    { id: "ctr", label: "میانگین نرخ کلیک (CTR)", value: formatPercent(totals.avg_ctr) },
    {
      id: "position",
      label: "میانگین جایگاه",
      value: faNumber(Math.round(totals.avg_position * 10) / 10),
    },
  ];

  return (
    <div className="space-y-6" data-testid="search-report-tab">
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {summaryCards.map((card) => (
          <article key={card.id} className="rounded-xl border bg-card p-5 shadow-card">
            <h3 className="text-sm text-muted-foreground">{card.label}</h3>
            <p className="mt-3 text-3xl font-bold tabular">{card.value}</p>
          </article>
        ))}
      </div>

      <SectionCard
        title="روند روزانه عملکرد جستجو"
        description="کلیک‌ها و نمایش‌های ثبت‌شده از Google Search Console"
        actions={isDemo ? <DemoBadge /> : undefined}
      >
        {daily_series.length === 0 ? (
          <p className="py-8 text-center text-sm text-muted-foreground">
            داده‌ای برای روند جستجو در این بازه زمانی موجود نیست.
          </p>
        ) : (
          <div dir="ltr">
            <ChartContainer config={SEARCH_CHART_CONFIG} className="aspect-auto h-64 w-full">
              <LineChart data={daily_series} margin={{ top: 8, bottom: 0 }}>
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
                <YAxis tickLine={false} axisLine={false} width={52} />
                <ChartTooltip content={<ChartTooltipContent />} />
                <Line
                  dataKey="clicks"
                  type="monotone"
                  stroke="var(--color-clicks)"
                  strokeWidth={2}
                  dot={false}
                />
                <Line
                  dataKey="impressions"
                  type="monotone"
                  stroke="var(--color-impressions)"
                  strokeWidth={2}
                  dot={false}
                />
              </LineChart>
            </ChartContainer>
          </div>
        )}
      </SectionCard>

      <div className="grid gap-6 xl:grid-cols-2">
        <SectionCard
          title="برترین صفحه‌ها"
          description="صفحه‌های دارای بیشترین کلیک در بازه انتخاب‌شده"
          actions={isDemo ? <DemoBadge /> : undefined}
          bodyClassName="p-0"
        >
          {top_pages.length === 0 ? (
            <p className="px-5 py-8 text-center text-sm text-muted-foreground">
              صفحه‌ای در این بازه یافت نشد.
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="text-start">صفحه</TableHead>
                  <TableHead className="text-start">کلیک</TableHead>
                  <TableHead className="hidden text-start sm:table-cell">نمایش</TableHead>
                  <TableHead className="text-start">جایگاه</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {top_pages.map((page) => (
                  <TableRow key={page.page_id}>
                    <TableCell className="max-w-xs truncate py-3">
                      <p className="truncate font-medium">{page.title || page.url}</p>
                      <p className="truncate font-mono text-xs text-muted-foreground">{page.url}</p>
                    </TableCell>
                    <TableCell className="tabular">{faNumber(page.clicks)}</TableCell>
                    <TableCell className="hidden tabular sm:table-cell">
                      {faNumber(page.impressions)}
                    </TableCell>
                    <TableCell className="tabular">
                      {faNumber(Math.round(page.avg_position * 10) / 10)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </SectionCard>

        <SectionCard
          title="برترین عبارت‌های جستجو"
          description="کوئری‌های با بیشترین کلیک در بازه انتخاب‌شده"
          actions={isDemo ? <DemoBadge /> : undefined}
          bodyClassName="p-0"
        >
          {top_queries.length === 0 ? (
            <p className="px-5 py-8 text-center text-sm text-muted-foreground">
              عبارت جستجویی در این بازه یافت نشد.
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="text-start">عبارت جستجو</TableHead>
                  <TableHead className="text-start">کلیک</TableHead>
                  <TableHead className="hidden text-start sm:table-cell">CTR</TableHead>
                  <TableHead className="text-start">جایگاه</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {top_queries.map((q) => (
                  <TableRow key={q.keyword_id}>
                    <TableCell className="py-3 font-medium">{q.query}</TableCell>
                    <TableCell className="tabular">{faNumber(q.clicks)}</TableCell>
                    <TableCell className="hidden tabular sm:table-cell">
                      {formatPercent(q.avg_ctr)}
                    </TableCell>
                    <TableCell className="tabular">
                      {faNumber(Math.round(q.avg_position * 10) / 10)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </SectionCard>
      </div>
    </div>
  );
}
