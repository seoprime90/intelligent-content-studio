import { StatusBadge } from "@/components/common/StatusBadge";
import type { DataSourceMode, IntegrationIndicator, Site, SiteIntegration } from "@/types/domain";
import type { StatusTone } from "@/config/lifecycle";

const INTEGRATION_LABELS: Record<SiteIntegration, string> = {
  wordpress: "WordPress",
  rankmath: "Rank Math",
  gsc: "Search Console",
};

const DEMO_INDICATOR_META: Record<IntegrationIndicator, { label: string; tone: StatusTone }> = {
  demo_connected: { label: "متصل (نمایشی)", tone: "success" },
  not_connected: { label: "متصل نیست", tone: "neutral" },
  unavailable: { label: "در دسترس نیست (نمایشی)", tone: "warning" },
  error: { label: "خطا (نمایشی)", tone: "danger" },
};

const LIVE_INDICATOR_META: Record<IntegrationIndicator, { label: string; tone: StatusTone }> = {
  demo_connected: { label: "متصل", tone: "success" },
  not_connected: { label: "متصل نیست", tone: "neutral" },
  unavailable: { label: "پلاگین یافت نشد", tone: "warning" },
  error: { label: "خطای اتصال", tone: "danger" },
};

export function ConnectionIndicators({
  site,
  compact,
  mode = "demo",
}: {
  site: Site;
  compact?: boolean;
  mode?: DataSourceMode;
}) {
  const meta = mode === "live" ? LIVE_INDICATOR_META : DEMO_INDICATOR_META;
  return (
    <ul className={compact ? "flex flex-wrap gap-1.5" : "grid gap-2 sm:grid-cols-3"}>
      {(Object.keys(INTEGRATION_LABELS) as SiteIntegration[]).map((k) => {
        const m = meta[site.connections[k]];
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
