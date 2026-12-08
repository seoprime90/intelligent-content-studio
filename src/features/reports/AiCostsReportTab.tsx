import { DemoBadge } from "@/components/common/DemoBadge";
import { SectionCard } from "@/components/common/SectionCard";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { faNumber } from "@/lib/format";
import type { AiCostsReportDto } from "@/types/reports";

function formatUsd(amount: number): string {
  return `$${amount.toFixed(2)}`;
}

function formatRate(rate: number): string {
  return `${faNumber(Math.round(rate * 1000) / 10)}٪`;
}

export function AiCostsReportTab({
  report,
  isDemo,
}: {
  report: AiCostsReportDto;
  isDemo: boolean;
}) {
  const summaryCards = [
    { id: "requests", label: "مجموع درخواست‌های AI", value: faNumber(report.total_requests) },
    { id: "tokens", label: "مجموع توکن‌های مصرفی", value: faNumber(report.total_tokens) },
    { id: "cost", label: "مجموع هزینه (دلار)", value: formatUsd(report.total_cost_usd) },
  ];

  return (
    <div className="space-y-6" data-testid="ai-costs-report-tab">
      <div className="grid gap-4 sm:grid-cols-3">
        {summaryCards.map((card) => (
          <article key={card.id} className="rounded-xl border bg-card p-5 shadow-card">
            <h3 className="text-sm text-muted-foreground">{card.label}</h3>
            <p className="mt-3 text-3xl font-bold tabular">{card.value}</p>
          </article>
        ))}
      </div>

      <div className="grid gap-6 xl:grid-cols-2">
        <SectionCard
          title="مصرف بر اساس قابلیت"
          description="تفکیک درخواست، توکن و هزینه بر اساس قابلیت‌های تولید"
          actions={isDemo ? <DemoBadge /> : undefined}
          bodyClassName="p-0"
        >
          {report.ai_cost_by_capability.length === 0 ? (
            <p className="px-5 py-8 text-center text-sm text-muted-foreground">
              داده‌ای برای مصرف قابلیت‌ها در این بازه یافت نشد.
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="text-start">قابلیت</TableHead>
                  <TableHead className="text-start">درخواست</TableHead>
                  <TableHead className="text-start">توکن</TableHead>
                  <TableHead className="text-start">هزینه</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {report.ai_cost_by_capability.map((item) => (
                  <TableRow key={item.capability}>
                    <TableCell className="py-3 font-mono text-xs">{item.capability}</TableCell>
                    <TableCell className="tabular">{faNumber(item.request_count)}</TableCell>
                    <TableCell className="tabular">{faNumber(item.total_tokens)}</TableCell>
                    <TableCell className="tabular font-mono">
                      {formatUsd(item.total_cost_usd)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </SectionCard>

        <SectionCard
          title="عملکرد و هزینه ارائه‌دهندگان"
          description="نرخ خطا، جایگزینی (Fallback) و هزینه هر ارائه‌دهنده"
          actions={isDemo ? <DemoBadge /> : undefined}
          bodyClassName="p-0"
        >
          {report.ai_cost_by_provider.length === 0 ? (
            <p className="px-5 py-8 text-center text-sm text-muted-foreground">
              داده‌ای برای ارائه‌دهندگان در این بازه یافت نشد.
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="text-start">ارائه‌دهنده</TableHead>
                  <TableHead className="text-start">درخواست</TableHead>
                  <TableHead className="hidden text-start sm:table-cell">نرخ خطا</TableHead>
                  <TableHead className="hidden text-start sm:table-cell">Fallback</TableHead>
                  <TableHead className="text-start">هزینه</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {report.ai_cost_by_provider.map((item) => (
                  <TableRow key={item.provider_name}>
                    <TableCell className="py-3 font-medium">{item.provider_name}</TableCell>
                    <TableCell className="tabular">{faNumber(item.request_count)}</TableCell>
                    <TableCell className="hidden tabular sm:table-cell">
                      {formatRate(item.error_rate)}
                    </TableCell>
                    <TableCell className="hidden tabular sm:table-cell">
                      {formatRate(item.fallback_rate)}
                    </TableCell>
                    <TableCell className="tabular font-mono">
                      {formatUsd(item.total_cost_usd)}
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
