import { SectionCard } from "@/components/common/SectionCard";
import { DemoBadge } from "@/components/common/DemoBadge";
import { LIFECYCLE, LIFECYCLE_ORDER } from "@/config/lifecycle";
import { faNumber } from "@/lib/format";
import type { LifecycleStage } from "@/types/domain";

export function LifecycleDistribution({ counts }: { counts: Record<LifecycleStage, number> }) {
  const total = LIFECYCLE_ORDER.reduce((s, k) => s + counts[k], 0);
  return (
    <SectionCard
      title="توزیع چرخه عمر محتوا"
      description={`${faNumber(total)} مقاله در همه مراحل`}
      actions={<DemoBadge />}
    >
      <div
        className="flex h-3 w-full overflow-hidden rounded-full bg-muted"
        role="img"
        aria-label="نمودار توزیع مراحل"
      >
        {LIFECYCLE_ORDER.map((k) => (
          <div
            key={k}
            className={LIFECYCLE[k].chart}
            style={{ width: `${(counts[k] / total) * 100}%` }}
          />
        ))}
      </div>
      <ul className="mt-5 space-y-3">
        {LIFECYCLE_ORDER.map((k) => (
          <li key={k} className="flex items-center gap-3 text-sm">
            <span className={`size-2.5 rounded-sm ${LIFECYCLE[k].chart}`} aria-hidden />
            <span className="flex-1">{LIFECYCLE[k].label}</span>
            <span className="tabular font-medium">{faNumber(counts[k])}</span>
            <span className="w-10 text-end text-xs tabular text-muted-foreground">
              {faNumber(Math.round((counts[k] / total) * 100))}٪
            </span>
          </li>
        ))}
      </ul>
    </SectionCard>
  );
}
