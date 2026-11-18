import { Plug } from "lucide-react";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import type { ExternalService, ServiceStatus } from "@/types/domain";

export const SERVICE_STATUS: Record<ServiceStatus, { label: string; tone: "danger" | "neutral" }> =
  {
    not_connected: { label: "متصل نیست", tone: "danger" },
    planned: { label: "برنامه‌ریزی‌شده", tone: "neutral" },
  };

export function ServicesPanel({
  services,
  compact,
}: {
  services: ExternalService[];
  compact?: boolean;
}) {
  return (
    <SectionCard
      title="سرویس‌های سیستم"
      description="هیچ سرویس خارجی در این فاز متصل نشده است."
      bodyClassName="p-0"
    >
      <ul
        className={
          compact ? "divide-y" : "grid divide-y sm:grid-cols-2 sm:divide-y-0 sm:gap-px sm:bg-border"
        }
      >
        {services.map((s) => (
          <li key={s.id} className="flex items-center gap-3 bg-card px-5 py-3">
            <span className="grid size-8 shrink-0 place-items-center rounded-md bg-muted text-muted-foreground">
              <Plug className="size-4" aria-hidden />
            </span>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium" dir="ltr" style={{ textAlign: "right" }}>
                {s.name}
              </p>
              <p className="truncate text-xs text-muted-foreground">{s.description}</p>
            </div>
            <StatusBadge tone={SERVICE_STATUS[s.status].tone}>
              {SERVICE_STATUS[s.status].label}
            </StatusBadge>
          </li>
        ))}
      </ul>
    </SectionCard>
  );
}
