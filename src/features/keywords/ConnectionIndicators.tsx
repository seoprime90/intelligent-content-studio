import { StatusBadge } from "@/components/common/StatusBadge";
import type { IntegrationIndicator, Site, SiteIntegration } from "@/types/domain";
import type { StatusTone } from "@/config/lifecycle";

export const INTEGRATION_LABELS: Record<SiteIntegration, string> = {
  wordpress: "WordPress",
  rankmath: "Rank Math",
  gsc: "Search Console",
};

export const INDICATOR_META: Record<IntegrationIndicator, { label: string; tone: StatusTone }> = {
  demo_connected: { label: "متصل (نمایشی)", tone: "success" },
  not_connected: { label: "متصل نیست", tone: "neutral" },
  error: { label: "خطا (نمایشی)", tone: "danger" },
};

export function ConnectionIndicators({ site, compact }: { site: Site; compact?: boolean }) {
  return (
    <ul className={compact ? "flex flex-wrap gap-1.5" : "grid gap-2 sm:grid-cols-3"}>
      {(Object.keys(INTEGRATION_LABELS) as SiteIntegration[]).map((k) => {
        const m = INDICATOR_META[site.connections[k]];
        return (
          <li
            key={k}
            className={
              compact ? "" : "flex items-center justify-between gap-2 rounded-lg border px-3 py-2"
            }
          >
            {!compact && <span className="text-sm font-medium">{INTEGRATION_LABELS[k]}</span>}
            <StatusBadge tone={m.tone}>
              {compact ? `${INTEGRATION_LABELS[k]}: ${m.label}` : m.label}
            </StatusBadge>
          </li>
        );
      })}
    </ul>
  );
}
