import { useState } from "react";
import { Pencil, Plus } from "lucide-react";
import { PageHeader } from "@/components/common/PageHeader";
import { DemoBadge } from "@/components/common/DemoBadge";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { faDate } from "@/lib/format";
import type { Site } from "@/types/domain";
import { useSites } from "./SiteContext";
import { SiteSelector } from "./SiteSelector";
import { ConnectionIndicators } from "./ConnectionIndicators";

export function SitesPage() {
  const { sites, activeSiteId, setActiveSiteId, setSiteStatus, upsertSite } = useSites();
  const [editing, setEditing] = useState<Site | "new" | null>(null);

  return (
    <>
      <PageHeader
        title="مدیریت سایت‌ها"
        description="سایت‌های تحت پوشش هوشمندی کلمات کلیدی. تغییرات فقط در همین نشست مرورگر نگه داشته می‌شوند."
        meta={<DemoBadge />}
      />
      <div className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <SiteSelector />
        <Button onClick={() => setEditing("new")}>
          <Plus className="size-4" /> افزودن سایت
        </Button>
      </div>

      <SectionCard
        title="سایت‌ها"
        description="اتصال‌ها نمایشی‌اند؛ هیچ اعتبارنامه‌ای ذخیره نمی‌شود."
        actions={<DemoBadge />}
        bodyClassName="p-0"
      >
        <ul className="divide-y">
          {sites.map((s) => {
            const isActive = s.siteId === activeSiteId;
            return (
              <li
                key={s.siteId}
                className="flex flex-col gap-3 p-5 lg:flex-row lg:items-center lg:justify-between"
              >
                <div className="min-w-0 space-y-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <p className="font-semibold">{s.name}</p>
                    <span className="text-xs text-muted-foreground" dir="ltr">
                      {s.domain}
                    </span>
                    <StatusBadge tone={s.status === "active" ? "success" : "neutral"}>
                      {s.status === "active" ? "فعال" : "غیرفعال"}
                    </StatusBadge>
                    {isActive && <StatusBadge tone="primary">سایت انتخاب‌شده</StatusBadge>}
                  </div>
                  <ConnectionIndicators site={s} compact />
                  <p className="text-xs text-muted-foreground">
                    آخرین همگام‌سازی: {s.lastSyncAt ? faDate(s.lastSyncAt) : "هرگز"}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-3">
                  <div className="flex items-center gap-2">
                    <Switch
                      id={`st-${s.siteId}`}
                      checked={s.status === "active"}
                      onCheckedChange={(c) => setSiteStatus(s.siteId, c ? "active" : "inactive")}
                    />
                    <Label htmlFor={`st-${s.siteId}`} className="text-sm">
                      فعال
                    </Label>
                  </div>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={s.status !== "active" || isActive}
                    onClick={() => setActiveSiteId(s.siteId)}
                  >
                    انتخاب
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setEditing(s)}
                    aria-label={`ویرایش ${s.name}`}
                  >
                    <Pencil className="size-4" /> ویرایش
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      </SectionCard>

      <SiteDialog
        site={editing}
        onClose={() => setEditing(null)}
        onSave={(site) => {
          upsertSite(site);
          setEditing(null);
        }}
        tenantId={sites[0]?.tenantId ?? "tenant-demo-001"}
      />
    </>
  );
}

function SiteDialog({
  site,
  onClose,
  onSave,
  tenantId,
}: {
  site: Site | "new" | null;
  onClose: () => void;
  onSave: (s: Site) => void;
  tenantId: string;
}) {
  const existing = site && site !== "new" ? site : null;
  return (
    <Dialog open={site !== null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent dir="rtl">
        <DialogHeader className="text-start">
          <DialogTitle>{existing ? "ویرایش سایت" : "افزودن سایت"}</DialogTitle>
          <DialogDescription>
            فقط وضعیت نمایشی محلی تغییر می‌کند. اتصال واقعی و اعتبارنامه در این مرحله پشتیبانی
            نمی‌شود.
          </DialogDescription>
        </DialogHeader>
        <form
          key={existing?.siteId ?? "new"}
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            const f = new FormData(e.currentTarget);
            const name = String(f.get("name") ?? "").trim();
            const domain = String(f.get("domain") ?? "")
              .trim()
              .toLowerCase();
            if (!name || !domain) return;
            onSave(
              existing
                ? { ...existing, name, domain }
                : {
                    siteId: `site-${Date.now().toString(36)}`,
                    tenantId,
                    name,
                    domain,
                    status: "active",
                    connections: {
                      wordpress: "not_connected",
                      rankmath: "not_connected",
                      gsc: "not_connected",
                    },
                    lastSyncAt: null,
                  },
            );
          }}
        >
          <div className="space-y-2">
            <Label htmlFor="site-name">نام سایت</Label>
            <Input id="site-name" name="name" required defaultValue={existing?.name} />
          </div>
          <div className="space-y-2">
            <Label htmlFor="site-domain">دامنه</Label>
            <Input
              id="site-domain"
              name="domain"
              required
              dir="ltr"
              placeholder="example.example"
              pattern="^[a-z0-9.-]+\.[a-z]{2,}$"
              defaultValue={existing?.domain}
            />
          </div>
          <DialogFooter className="gap-2">
            <Button type="button" variant="outline" onClick={onClose}>
              انصراف
            </Button>
            <Button type="submit">ذخیره</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
