import { Construction, Lock } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageHeader } from "./PageHeader";
import { EmptyState } from "./EmptyState";
import { SectionCard } from "./SectionCard";
import { StatusBadge } from "./StatusBadge";

interface Props {
  title: string;
  description: string;
  icon: LucideIcon;
  capabilities: string[];
  dependsOn: string[];
}

/** Shared scaffold for modules not built yet. Primary action is visibly disabled. */
export function PlaceholderPage({ title, description, icon, capabilities, dependsOn }: Props) {
  return (
    <>
      <PageHeader
        title={title}
        description={description}
        meta={<StatusBadge tone="neutral">در دست طراحی</StatusBadge>}
      />
      <div className="grid gap-5 lg:grid-cols-3">
        <div className="lg:col-span-2">
          <EmptyState
            icon={icon}
            title="این بخش هنوز پیاده‌سازی نشده است"
            description="رابط کاربری این ماژول در فازهای بعدی و پس از اتصال به بک‌اند ICPE ساخته می‌شود. هیچ داده یا عملیاتی در این صفحه فعال نیست."
          >
            <Button disabled aria-disabled title="Not available yet">
              <Lock className="size-4" aria-hidden /> عملیات غیرفعال (به‌زودی)
            </Button>
          </EmptyState>
        </div>
        <div className="space-y-5">
          <SectionCard title="قابلیت‌های برنامه‌ریزی‌شده">
            <ul className="space-y-2.5 text-sm">
              {capabilities.map((c) => (
                <li key={c} className="flex items-start gap-2">
                  <Construction
                    className="mt-0.5 size-4 shrink-0 text-muted-foreground"
                    aria-hidden
                  />
                  {c}
                </li>
              ))}
            </ul>
          </SectionCard>
          <SectionCard title="وابستگی‌ها">
            <div className="flex flex-wrap gap-2">
              {dependsOn.map((d) => (
                <StatusBadge key={d} tone="neutral">
                  {d}
                </StatusBadge>
              ))}
            </div>
          </SectionCard>
        </div>
      </div>
    </>
  );
}
