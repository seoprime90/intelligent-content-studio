import { Globe } from "lucide-react";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useSites } from "./SiteContext";

/** Reusable active-site picker for any Keyword Intelligence route. Only active sites are selectable. */
export function SiteSelector({ className }: { className?: string }) {
  const { sites, activeSiteId, setActiveSiteId } = useSites();
  const usable = sites.filter((s) => s.status === "active");
  return (
    <div className={className}>
      <Select dir="rtl" value={activeSiteId ?? ""} onValueChange={setActiveSiteId}>
        <SelectTrigger
          className="w-full min-w-56 gap-2 bg-card sm:w-80 [&>span]:truncate"
          aria-label="انتخاب سایت فعال"
        >
          <Globe className="size-4 text-muted-foreground" aria-hidden />
          <SelectValue placeholder="سایت فعالی وجود ندارد" />
        </SelectTrigger>
        <SelectContent>
          {usable.map((s) => (
            <SelectItem key={s.siteId} value={s.siteId}>
              <span className="font-medium">{s.name}</span>
              <span className="ms-2 text-xs text-muted-foreground" dir="ltr">
                {s.domain}
              </span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}
