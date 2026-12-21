import { useState } from "react";
import { Pencil, Plug, Plus, ShieldCheck } from "lucide-react";
import { PageHeader } from "@/components/common/PageHeader";
import { DemoBadge } from "@/components/common/DemoBadge";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { icpeClient } from "@/lib/api/icpeClient";
import { faDate } from "@/lib/format";
import type { Site } from "@/types/domain";
import { SiteHydrationGate, useSites } from "./SiteContext";
import { SiteSelector } from "./SiteSelector";
import { ConnectionIndicators } from "./ConnectionIndicators";
import { WordPressCapabilitiesDialog } from "@/features/wordpress/WordPressCapabilitiesDialog";
import {
  GscJsonError,
  formatGscBackendError,
  parseAndValidateServiceAccountJson,
  parseServiceAccountJson,
} from "./gscServiceAccount";

export { parseServiceAccountJson };

export function SitesPage() {
  return (
    <SiteHydrationGate>
      <SitesPageContent />
    </SiteHydrationGate>
  );
}

function SitesPageContent() {
  const { mode, sites, activeSiteId, setActiveSiteId, setSiteStatus, upsertSite, refreshSites } =
    useSites();
  const [editing, setEditing] = useState<Site | "new" | null>(null);
  const [configuring, setConfiguring] = useState<Site | null>(null);
  const [inspectingCaps, setInspectingCaps] = useState<Site | null>(null);

  return (
    <>
      <PageHeader
        title="مدیریت سایت‌ها"
        description={
          mode === "live"
            ? "سایت‌های تحت پوشش هوشمندی کلمات کلیدی و تنظیمات اتصال به WordPress و Search Console."
            : "سایت‌های تحت پوشش هوشمندی کلمات کلیدی. تغییرات فقط در همین نشست مرورگر نگه داشته می‌شوند."
        }
        meta={
          mode === "live" ? (
            <StatusBadge tone="success">متصل به FastAPI</StatusBadge>
          ) : (
            <DemoBadge />
          )
        }
      />
      <div className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <SiteSelector />
        <Button onClick={() => setEditing("new")}>
          <Plus className="size-4" /> افزودن سایت
        </Button>
      </div>

      <SectionCard
        title="سایت‌ها"
        description={
          mode === "live"
            ? "اعتبارنامه‌ها به‌صورت رمزنگاری‌شده در بک‌اند FastAPI ذخیره می‌شوند و به مرورگر برگردانده نمی‌شوند."
            : "اتصال‌ها نمایشی‌اند؛ هیچ اعتبارنامه‌ای ذخیره نمی‌شود."
        }
        actions={mode === "live" ? undefined : <DemoBadge />}
        bodyClassName="p-0"
      >
        {sites.length === 0 ? (
          <div className="p-8 text-center text-sm text-muted-foreground">
            هنوز سایتی ثبت نشده است. با دکمه «افزودن سایت» اولین سایت خود را اضافه کنید.
          </div>
        ) : (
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
                    <ConnectionIndicators site={s} compact mode={mode} />
                    <p className="text-xs text-muted-foreground">
                      آخرین همگام‌سازی: {s.lastSyncAt ? faDate(s.lastSyncAt) : "هرگز"}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-3">
                    <div className="flex items-center gap-2">
                      <Switch
                        id={`st-${s.siteId}`}
                        checked={s.status === "active"}
                        onCheckedChange={(c) =>
                          void setSiteStatus(s.siteId, c ? "active" : "inactive")
                        }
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
                    {mode === "live" && (
                      <>
                        <Button size="sm" variant="outline" onClick={() => setConfiguring(s)}>
                          <Plug className="size-4" /> تنظیم اتصال
                        </Button>
                        <Button size="sm" variant="outline" onClick={() => setInspectingCaps(s)}>
                          <ShieldCheck className="size-4" /> قابلیت‌های WP
                        </Button>
                      </>
                    )}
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
        )}
      </SectionCard>

      <SiteDialog
        site={editing}
        mode={mode}
        onClose={() => setEditing(null)}
        onSave={async (site) => {
          await upsertSite(site);
          setEditing(null);
        }}
        tenantId={sites[0]?.tenantId ?? "tenant-demo-001"}
      />

      {configuring && (
        <IntegrationDialog
          site={configuring}
          onClose={() => setConfiguring(null)}
          onSaved={async () => {
            await refreshSites();
            setConfiguring(null);
          }}
        />
      )}

      {inspectingCaps && (
        <WordPressCapabilitiesDialog
          site={inspectingCaps}
          onClose={() => setInspectingCaps(null)}
        />
      )}
    </>
  );
}

function SiteDialog({
  site,
  mode,
  onClose,
  onSave,
  tenantId,
}: {
  site: Site | "new" | null;
  mode: "live" | "demo";
  onClose: () => void;
  onSave: (s: Site) => Promise<void>;
  tenantId: string;
}) {
  const existing = site && site !== "new" ? site : null;
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  return (
    <Dialog open={site !== null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent dir="rtl">
        <DialogHeader className="text-start">
          <DialogTitle>{existing ? "ویرایش سایت" : "افزودن سایت"}</DialogTitle>
          <DialogDescription>
            {mode === "live"
              ? "اطلاعات سایت در پایگاه داده PostgreSQL ذخیره می‌شود."
              : "فقط وضعیت نمایشی محلی تغییر می‌کند. اتصال واقعی و اعتبارنامه در این مرحله پشتیبانی نمی‌شود."}
          </DialogDescription>
        </DialogHeader>
        <form
          key={existing?.siteId ?? "new"}
          className="space-y-4"
          onSubmit={async (e) => {
            e.preventDefault();
            setError(null);
            const f = new FormData(e.currentTarget);
            const name = String(f.get("name") ?? "").trim();
            const domain = String(f.get("domain") ?? "")
              .trim()
              .toLowerCase();
            if (!name || !domain) return;
            setSaving(true);
            try {
              await onSave(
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
            } catch (err) {
              setError(err instanceof Error ? err.message : "خطا در ذخیره سایت");
            } finally {
              setSaving(false);
            }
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
              placeholder="example.com"
              pattern="^[a-z0-9.\-]+\.[a-z]{2,}$"
              defaultValue={existing?.domain}
            />
          </div>
          {error && <p className="text-xs text-destructive">{error}</p>}
          <DialogFooter className="gap-2">
            <Button type="button" variant="outline" onClick={onClose}>
              انصراف
            </Button>
            <Button type="submit" disabled={saving}>
              {saving ? "در حال ذخیره…" : "ذخیره"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function IntegrationDialog({
  site,
  onClose,
  onSaved,
}: {
  site: Site;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const [wpUrl, setWpUrl] = useState(`https://${site.domain}`);
  const [wpUser, setWpUser] = useState("");
  const [wpPass, setWpPass] = useState("");
  const [includeDrafts, setIncludeDrafts] = useState(false);

  const [gscUri, setGscUri] = useState(`https://${site.domain}/`);
  const [gscJson, setGscJson] = useState("");
  const [gscNotice, setGscNotice] = useState<string | null>(null);

  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const validateGscLocally = () => {
    setMsg(null);
    setGscNotice(null);
    try {
      const result = parseAndValidateServiceAccountJson(gscJson);
      setGscNotice(
        result.recoveredMultilinePem
          ? "ساختار Service Account JSON معتبر است و شکستگی خط‌های خام داخل private_key به‌صورت امن نرمال‌سازی شد."
          : "ساختار Service Account JSON معتبر است و آماده ارسال به سرور می‌باشد.",
      );
    } catch (err) {
      setMsg(
        err instanceof GscJsonError
          ? err.message
          : "ساختار JSON نامعتبر است. لطفاً محتوای فایل Service Account را بررسی کنید.",
      );
    }
  };

  const saveWp = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    setGscNotice(null);
    try {
      const res = await icpeClient.configureWordPress(site.siteId, {
        base_url: wpUrl.trim(),
        username: wpUser.trim(),
        ...(wpPass.trim() ? { app_password: wpPass.trim() } : {}),
        include_drafts: includeDrafts,
      });
      setWpPass("");
      if (res.status === "connected") {
        await onSaved();
      } else {
        setMsg(res.last_error ?? "اتصال WordPress برقرار نشد");
      }
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "خطا در ثبت تنظیمات WordPress");
    } finally {
      setBusy(false);
    }
  };

  const saveGsc = async (e: React.FormEvent) => {
    e.preventDefault();
    setMsg(null);
    setGscNotice(null);

    let parsed: Record<string, unknown> | undefined;
    if (gscJson.trim()) {
      try {
        parsed = parseAndValidateServiceAccountJson(gscJson).data;
      } catch (err) {
        setMsg(
          err instanceof GscJsonError
            ? err.message
            : "ساختار JSON نامعتبر است. لطفاً محتوای فایل Service Account را بررسی کنید.",
        );
        return;
      }
    }

    setBusy(true);
    try {
      const res = await icpeClient.configureGsc(site.siteId, {
        property_uri: gscUri.trim(),
        ...(parsed ? { service_account_json: parsed } : {}),
      });
      if (res.status === "connected") {
        setGscJson("");
        await onSaved();
      } else {
        setMsg(formatGscBackendError(res.last_error));
      }
    } catch (err) {
      setMsg(formatGscBackendError(err instanceof Error ? err.message : null));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent dir="rtl" className="max-w-lg">
        <DialogHeader className="text-start">
          <DialogTitle>تنظیم اتصال‌های {site.name}</DialogTitle>
          <DialogDescription>
            اطلاعات احراز هویت مستقیماً به FastAPI ارسال و رمزنگاری می‌شوند.
          </DialogDescription>
        </DialogHeader>
        <Tabs
          defaultValue="wp"
          dir="rtl"
          onValueChange={() => {
            setMsg(null);
            setGscNotice(null);
          }}
        >
          <TabsList className="grid w-full grid-cols-2">
            <TabsTrigger value="wp">WordPress + Rank Math</TabsTrigger>
            <TabsTrigger value="gsc">Google Search Console</TabsTrigger>
          </TabsList>
          <TabsContent value="wp" className="pt-3">
            <form onSubmit={saveWp} className="space-y-3">
              <div className="space-y-1">
                <Label>نشانی پایه سایت</Label>
                <Input
                  dir="ltr"
                  value={wpUrl}
                  onChange={(e) => setWpUrl(e.target.value)}
                  required
                />
              </div>
              <div className="space-y-1">
                <Label>نام کاربری WordPress</Label>
                <Input
                  dir="ltr"
                  value={wpUser}
                  onChange={(e) => setWpUser(e.target.value)}
                  required
                />
              </div>
              <div className="space-y-1">
                <Label>Application Password</Label>
                <Input
                  dir="ltr"
                  type="password"
                  value={wpPass}
                  onChange={(e) => setWpPass(e.target.value)}
                  placeholder="xxxx xxxx xxxx xxxx"
                />
              </div>
              <div className="flex items-center gap-2">
                <Checkbox
                  id="wp-drafts"
                  checked={includeDrafts}
                  onCheckedChange={(v) => setIncludeDrafts(Boolean(v))}
                />
                <Label htmlFor="wp-drafts" className="text-sm">
                  همگام‌سازی پیش‌نویس‌ها (Draft / Pending)
                </Label>
              </div>
              {msg && <p className="text-xs text-destructive">{msg}</p>}
              <DialogFooter>
                <Button type="submit" disabled={busy}>
                  {busy ? "در حال بررسی…" : "تست و ذخیره اتصال WordPress"}
                </Button>
              </DialogFooter>
            </form>
          </TabsContent>
          <TabsContent value="gsc" className="pt-3">
            <form onSubmit={saveGsc} className="space-y-3">
              <div className="space-y-1">
                <Label htmlFor="gsc-property-uri">Property URI</Label>
                <Input
                  id="gsc-property-uri"
                  dir="ltr"
                  value={gscUri}
                  onChange={(e) => setGscUri(e.target.value)}
                  placeholder="sc-domain:example.com"
                  required
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="gsc-service-account-json">
                  Service Account JSON (اختیاری در به‌روزرسانی)
                </Label>
                <Textarea
                  id="gsc-service-account-json"
                  dir="ltr"
                  rows={5}
                  value={gscJson}
                  onChange={(e) => {
                    setGscJson(e.target.value);
                    setGscNotice(null);
                    setMsg(null);
                  }}
                  placeholder='{"type":"service_account",...}'
                />
              </div>
              {gscNotice && (
                <p className="text-xs text-emerald-700 dark:text-emerald-400" role="status">
                  {gscNotice}
                </p>
              )}
              {msg && (
                <p className="text-xs text-destructive" role="alert">
                  {msg}
                </p>
              )}
              <DialogFooter className="gap-2">
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy || !gscJson.trim()}
                  onClick={validateGscLocally}
                >
                  اعتبارسنجی JSON
                </Button>
                <Button type="submit" disabled={busy}>
                  {busy ? "در حال بررسی…" : "تست و ذخیره اتصال GSC"}
                </Button>
              </DialogFooter>
            </form>
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
