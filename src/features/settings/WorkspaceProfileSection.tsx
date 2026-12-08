import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { AlertCircle, CheckCircle2, HardDrive, Loader2, RotateCcw, Save } from "lucide-react";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { IcpeApiError, icpeClient } from "@/lib/api/icpeClient";
import type { Site } from "@/types/domain";
import type { DefaultLocale, TenantSettingsDto } from "@/types/settings";

const TONE_OPTIONS: { value: string; label: string }[] = [
  { value: "professional", label: "حرفه‌ای (Professional)" },
  { value: "editorial", label: "تحلیلی و خبری (Editorial)" },
  { value: "friendly", label: "صمیمی و روان (Friendly)" },
  { value: "academic", label: "تخصصی و آموزشی (Academic)" },
  { value: "persuasive", label: "متقاعدکننده (Persuasive)" },
];

function formatBytes(bytes: number): string {
  if (bytes >= 1024 * 1024 * 1024) {
    return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB (${bytes.toLocaleString("fa-IR")} بایت)`;
  }
  if (bytes >= 1024 * 1024) {
    return `${(bytes / (1024 * 1024)).toFixed(1)} MiB (${bytes.toLocaleString("fa-IR")} بایت)`;
  }
  return `${bytes.toLocaleString("fa-IR")} بایت`;
}

function formatError(err: unknown): string {
  if (err instanceof IcpeApiError) {
    if (err.status === 403) {
      return "شما مجوز ویرایش تنظیمات فضای کاری را ندارید.";
    }
    if (err.status === 404) {
      return "سایت انتخاب‌شده یافت نشد یا متعلق به این فضای کاری نیست.";
    }
    return err.message;
  }
  return "خطا در ارتباط با سرور برای بارگذاری یا ذخیره تنظیمات.";
}

export function WorkspaceProfileSection() {
  const [settings, setSettings] = useState<TenantSettingsDto | null>(null);
  const [sites, setSites] = useState<Site[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveSuccess, setSaveSuccess] = useState<string | null>(null);

  const [displayName, setDisplayName] = useState("");
  const [defaultLocale, setDefaultLocale] = useState<DefaultLocale>("fa-IR");
  const [defaultTone, setDefaultTone] = useState("professional");
  const [defaultSiteId, setDefaultSiteId] = useState("");

  const syncFormFromSettings = useCallback((data: TenantSettingsDto) => {
    setDisplayName(data.workspace_display_name ?? "");
    setDefaultLocale(data.default_locale);
    setDefaultTone(data.default_tone);
    setDefaultSiteId(data.default_site_id ?? "");
  }, []);

  const loadData = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const [settingsRes, sitesRes] = await Promise.all([
        icpeClient.getTenantSettings(),
        icpeClient.listSites().catch(() => [] as Site[]),
      ]);
      setSettings(settingsRes);
      setSites(sitesRes);
      syncFormFromSettings(settingsRes);
    } catch (err) {
      setLoadError(formatError(err));
    } finally {
      setLoading(false);
    }
  }, [syncFormFromSettings]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const isDirty = useMemo(() => {
    if (!settings) return false;
    const normalizedName = displayName.trim() || null;
    const normalizedSite = defaultSiteId || null;
    return (
      normalizedName !== settings.workspace_display_name ||
      defaultLocale !== settings.default_locale ||
      defaultTone.trim() !== settings.default_tone ||
      normalizedSite !== settings.default_site_id
    );
  }, [defaultLocale, defaultSiteId, defaultTone, displayName, settings]);

  useEffect(() => {
    if (!isDirty) return;
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [isDirty]);

  const toneOptions = useMemo(() => {
    if (TONE_OPTIONS.some((t) => t.value === defaultTone)) {
      return TONE_OPTIONS;
    }
    return [...TONE_OPTIONS, { value: defaultTone, label: defaultTone }];
  }, [defaultTone]);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setSaveError(null);
    setSaveSuccess(null);

    const trimmedName = displayName.trim();
    if (trimmedName.length > 120) {
      setSaveError("نام نمایشی فضای کاری نباید بیشتر از ۱۲۰ کاراکتر باشد.");
      return;
    }
    const trimmedTone = defaultTone.trim();
    if (!trimmedTone) {
      setSaveError("لحن پیش‌فرض محتوا نمی‌تواند خالی باشد.");
      return;
    }

    setSaving(true);
    try {
      const updated = await icpeClient.updateTenantSettings({
        workspace_display_name: trimmedName || null,
        default_locale: defaultLocale,
        default_tone: trimmedTone,
        default_site_id: defaultSiteId || null,
      });
      setSettings(updated);
      syncFormFromSettings(updated);
      setSaveSuccess("تنظیمات فضای کاری با موفقیت ذخیره شد.");
    } catch (err) {
      setSaveError(formatError(err));
    } finally {
      setSaving(false);
    }
  }

  function handleReset() {
    if (!settings) return;
    syncFormFromSettings(settings);
    setSaveError(null);
    setSaveSuccess(null);
  }

  if (loading) {
    return (
      <div className="flex items-center gap-2 py-8 text-sm text-muted-foreground" role="status">
        <Loader2 className="size-4 animate-spin" aria-hidden />
        <span>در حال بارگذاری تنظیمات فضای کاری...</span>
      </div>
    );
  }

  if (loadError || !settings) {
    return (
      <SectionCard title="خطا در بارگذاری تنظیمات">
        <div className="flex flex-col gap-3">
          <p className="text-sm text-destructive">{loadError ?? "تنظیمات در دسترس نیست."}</p>
          <div>
            <Button type="button" variant="outline" size="sm" onClick={() => void loadData()}>
              تلاش مجدد
            </Button>
          </div>
        </div>
      </SectionCard>
    );
  }

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="lg:col-span-2">
        <SectionCard
          title="نمایه و پیش‌فرض‌های فضای کاری"
          description="تنظیم نام نمایشی، زبان، لحن پیش‌فرض تولید محتوا و سایت پیش‌فرض برای این فضای کاری."
          actions={
            isDirty ? <StatusBadge tone="warning">تغییرات ذخیره‌نشده</StatusBadge> : undefined
          }
        >
          <form onSubmit={(e) => void handleSubmit(e)} className="space-y-5">
            {saveError ? (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive"
              >
                <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
                <span>{saveError}</span>
              </div>
            ) : null}

            {saveSuccess ? (
              <div
                role="status"
                className="flex items-start gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-700"
              >
                <CheckCircle2 className="mt-0.5 size-4 shrink-0" aria-hidden />
                <span>{saveSuccess}</span>
              </div>
            ) : null}

            <div className="space-y-2">
              <Label htmlFor="workspace-display-name">نام نمایشی فضای کاری</Label>
              <Input
                id="workspace-display-name"
                value={displayName}
                onChange={(e) => {
                  setDisplayName(e.target.value);
                  setSaveSuccess(null);
                }}
                maxLength={120}
                placeholder="مثال: استودیوی محتوای سپهر"
              />
              <p className="text-xs text-muted-foreground">
                اختیاری (حداکثر ۱۲۰ کاراکتر). در صورت خالی‌ماندن مقدار پیش‌فرض سامانه استفاده
                می‌شود.
              </p>
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor="default-locale">زبان و محلی‌سازی پیش‌فرض</Label>
                <select
                  id="default-locale"
                  value={defaultLocale}
                  onChange={(e) => {
                    setDefaultLocale(e.target.value as DefaultLocale);
                    setSaveSuccess(null);
                  }}
                  className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <option value="fa-IR">فارسی (fa-IR)</option>
                  <option value="en-US">انگلیسی (en-US)</option>
                </select>
              </div>

              <div className="space-y-2">
                <Label htmlFor="default-tone">لحن پیش‌فرض محتوا</Label>
                <select
                  id="default-tone"
                  value={defaultTone}
                  onChange={(e) => {
                    setDefaultTone(e.target.value);
                    setSaveSuccess(null);
                  }}
                  className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  {toneOptions.map((tone) => (
                    <option key={tone.value} value={tone.value}>
                      {tone.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="space-y-2">
              <Label htmlFor="default-site-id">سایت پیش‌فرض</Label>
              <select
                id="default-site-id"
                value={defaultSiteId}
                onChange={(e) => {
                  setDefaultSiteId(e.target.value);
                  setSaveSuccess(null);
                }}
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              >
                <option value="">بدون سایت پیش‌فرض</option>
                {sites.map((site) => (
                  <option key={site.siteId} value={site.siteId}>
                    {site.name} ({site.domain})
                  </option>
                ))}
              </select>
              {sites.length === 0 ? (
                <p className="text-xs text-muted-foreground">
                  هنوز سایتی در این فضای کاری ثبت نشده است.
                </p>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-3 pt-2">
              <Button type="submit" disabled={saving || !isDirty}>
                {saving ? (
                  <>
                    <Loader2 className="me-2 size-4 animate-spin" aria-hidden />
                    در حال ذخیره...
                  </>
                ) : (
                  <>
                    <Save className="me-2 size-4" aria-hidden />
                    ذخیره تنظیمات
                  </>
                )}
              </Button>
              <Button
                type="button"
                variant="outline"
                onClick={handleReset}
                disabled={saving || !isDirty}
              >
                <RotateCcw className="me-2 size-4" aria-hidden />
                بازنشانی تغییرات
              </Button>
            </div>
          </form>
        </SectionCard>
      </div>

      <div>
        <SectionCard
          title="سهمیه رسانه (فقط خواندنی)"
          description="محدودیت‌های ذخیره‌سازی و تعداد فایل رسانه تعریف‌شده برای این فضای کاری."
          actions={<HardDrive className="size-4 text-muted-foreground" aria-hidden />}
        >
          <dl className="space-y-4 text-sm">
            <div className="rounded-lg border bg-muted/30 p-3">
              <dt className="text-xs text-muted-foreground">سهمیه فضای ذخیره‌سازی رسانه</dt>
              <dd className="mt-1 font-semibold" data-testid="media-quota-bytes">
                {formatBytes(settings.media_quota_bytes)}
              </dd>
            </div>
            <div className="rounded-lg border bg-muted/30 p-3">
              <dt className="text-xs text-muted-foreground">حداکثر تعداد فایل رسانه فعال</dt>
              <dd className="mt-1 font-semibold" data-testid="media-quota-count">
                {settings.media_quota_count.toLocaleString("fa-IR")} فایل
              </dd>
            </div>
            <div className="text-xs text-muted-foreground">
              {settings.updated_at ? (
                <span>
                  آخرین به‌روزرسانی: {new Date(settings.updated_at).toLocaleString("fa-IR")}
                </span>
              ) : (
                <span>تنظیمات پیش‌فرض سامانه فعال است (هنوز ویرایش اختصاصی ذخیره نشده).</span>
              )}
            </div>
          </dl>
        </SectionCard>
      </div>
    </div>
  );
}
