import { TrendingDown, TrendingUp } from "lucide-react";
import { DemoBadge } from "@/components/common/DemoBadge";
import { faNumber } from "@/lib/format";
import type { Kpi } from "@/types/domain";

export function KpiGrid({ items }: { items: Kpi[] }) {
  return (
    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
      {items.map((k) => (
        <KpiCard key={k.id} kpi={k} />
      ))}
    </div>
  );
}

function KpiCard({ kpi }: { kpi: Kpi }) {
  const up = (kpi.deltaPct ?? 0) >= 0;
  return (
    <article className="relative overflow-hidden rounded-xl border bg-card p-5 shadow-card">
      <div className="flex items-start justify-between gap-2">
        <h3 className="text-sm text-muted-foreground">{kpi.label}</h3>
        <DemoBadge label="نمایشی" />
      </div>
      <p className="mt-3 text-3xl font-bold tabular">{faNumber(kpi.value)}</p>
      <p className="mt-2 flex items-center gap-1.5 text-xs text-muted-foreground">
        {kpi.deltaPct !== undefined && (
          <span
            className={
              up
                ? "inline-flex items-center gap-0.5 font-medium text-success"
                : "inline-flex items-center gap-0.5 font-medium text-destructive"
            }
          >
            {up ? (
              <TrendingUp className="size-3.5" aria-hidden />
            ) : (
              <TrendingDown className="size-3.5" aria-hidden />
            )}
            {faNumber(Math.abs(kpi.deltaPct))}٪
          </span>
        )}
        {kpi.hint}
      </p>
    </article>
  );
}
