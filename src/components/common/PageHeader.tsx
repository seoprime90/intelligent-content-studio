import type { ReactNode } from "react";

export function PageHeader({
  title,
  description,
  meta,
}: {
  title: string;
  description?: string;
  meta?: ReactNode;
}) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">{title}</h1>
        {description && (
          <p className="mt-1 max-w-2xl text-sm leading-7 text-muted-foreground">{description}</p>
        )}
      </div>
      {meta && <div className="flex items-center gap-2">{meta}</div>}
    </div>
  );
}
