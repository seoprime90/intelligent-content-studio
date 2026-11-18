import { SectionCard } from "@/components/common/SectionCard";
import { DemoBadge } from "@/components/common/DemoBadge";
import { faDate } from "@/lib/format";
import type { ActivityItem } from "@/types/domain";

export function ActivityFeed({ items }: { items: ActivityItem[] }) {
  return (
    <SectionCard title="فعالیت‌های اخیر" actions={<DemoBadge />}>
      <ol className="relative space-y-5 border-s ps-5">
        {items.map((a) => (
          <li key={a.id} className="relative">
            <span
              className="absolute -start-[25px] top-1.5 size-2.5 rounded-full border-2 border-card bg-primary"
              aria-hidden
            />
            <p className="text-sm leading-6">
              <span className="font-medium">{a.actor}</span> {a.action}:{" "}
              <span className="text-muted-foreground">«{a.target}»</span>
            </p>
            <time dateTime={a.at} className="text-xs text-muted-foreground">
              {faDate(a.at)}
            </time>
          </li>
        ))}
      </ol>
    </SectionCard>
  );
}
