import { FlaskConical } from "lucide-react";
import { cn } from "@/lib/utils";

/** Marks mock data so it can never be mistaken for live system data. */
export function DemoBadge({
  className,
  label = "داده نمایشی",
}: {
  className?: string;
  label?: string;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full border border-demo/30 bg-demo-soft px-2 py-0.5 text-[11px] font-medium text-demo",
        className,
      )}
      title="Demo data — not loaded from a live system"
    >
      <FlaskConical className="size-3" aria-hidden />
      {label}
    </span>
  );
}
