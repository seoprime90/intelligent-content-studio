import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Loader2, RefreshCw, ShieldCheck, XCircle } from "lucide-react";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { Site } from "@/types/domain";
import { useAuth } from "@/features/auth/useAuth";
import { IcpeApiError, icpeClient, type WordPressCapabilityDto } from "@/lib/api/icpeClient";
import { faDate } from "@/lib/format";

const RANKMATH_MODE_LABELS: Record<WordPressCapabilityDto["rankmath_advertised_mode"], string> = {
  rest_meta: "REST Meta (wp/v2/posts)",
  rankmath_api: "Rank Math API (rankmath/v1)",
  none: "غیرفعال / بدون دسترسی نوشتن",
};

export function WordPressCapabilitiesDialog({
  site,
  onClose,
}: {
  site: Site;
  onClose: () => void;
}) {
  const { activeTenant } = useAuth();
  const queryClient = useQueryClient();
  const role = activeTenant?.role ?? "viewer";
  const canTestConnection = role === "owner" || role === "admin";
  const canDiscover = role === "owner" || role === "admin" || role === "editor";

  const [busyAction, setBusyAction] = useState<"test" | "discover" | null>(null);
  const [actionMsg, setActionMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const capQuery = useQuery({
    queryKey: ["wp-capabilities", site.siteId],
    queryFn: async (): Promise<WordPressCapabilityDto | null> => {
      try {
        return await icpeClient.getWordPressCapabilities(site.siteId);
      } catch (err) {
        if (err instanceof IcpeApiError && err.status === 404) {
          return null;
        }
        throw err;
      }
    },
  });

  const handleTest = async () => {
    setBusyAction("test");
    setActionMsg(null);
    try {
      const res = await icpeClient.testWordPressConnection(site.siteId);
      setActionMsg({ ok: res.ok, text: res.message });
    } catch (err) {
      setActionMsg({
        ok: false,
        text: err instanceof Error ? err.message : "خطا در تست اتصال WordPress",
      });
    } finally {
      setBusyAction(null);
    }
  };

  const handleDiscover = async () => {
    setBusyAction("discover");
    setActionMsg(null);
    try {
      const cap = await icpeClient.discoverWordPressCapabilities(site.siteId);
      queryClient.setQueryData(["wp-capabilities", site.siteId], cap);
      setActionMsg({
        ok: true,
        text: "کشف قابلیت‌های WordPress و Rank Math به‌صورت فقط-خواندنی انجام شد.",
      });
    } catch (err) {
      setActionMsg({
        ok: false,
        text: err instanceof Error ? err.message : "خطا در کشف قابلیت‌های WordPress",
      });
    } finally {
      setBusyAction(null);
    }
  };

  const cap = capQuery.data;

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent dir="rtl" className="max-w-xl">
        <DialogHeader className="text-start">
          <DialogTitle>قابلیت‌های WordPress و Rank Math — {site.name}</DialogTitle>
          <DialogDescription>
            بررسی وضعیت REST API، گوتنبرگ و حالت تبلیغ‌شده/تأییدشده Rank Math (فقط پیش‌نویس).
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-center gap-2">
          {canTestConnection && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busyAction !== null}
              onClick={handleTest}
            >
              {busyAction === "test" ? (
                <Loader2 className="me-1 h-4 w-4 animate-spin" />
              ) : (
                <ShieldCheck className="me-1 h-4 w-4" />
              )}
              تست اتصال SSRF-امن
            </Button>
          )}
          {canDiscover && (
            <Button type="button" size="sm" disabled={busyAction !== null} onClick={handleDiscover}>
              {busyAction === "discover" ? (
                <Loader2 className="me-1 h-4 w-4 animate-spin" />
              ) : (
                <RefreshCw className="me-1 h-4 w-4" />
              )}
              کشف قابلیت‌ها (فقط-خواندنی)
            </Button>
          )}
        </div>

        {actionMsg && (
          <div
            className={`rounded-lg border px-3 py-2 text-xs ${
              actionMsg.ok
                ? "border-emerald-200 bg-emerald-50 text-emerald-900"
                : "border-destructive/40 bg-destructive/5 text-destructive"
            }`}
          >
            {actionMsg.text}
          </div>
        )}

        {capQuery.isLoading ? (
          <div className="flex items-center gap-2 py-6 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            در حال دریافت قابلیت‌های ثبت‌شده…
          </div>
        ) : capQuery.isError ? (
          <p className="text-xs text-destructive">
            {capQuery.error instanceof Error
              ? capQuery.error.message
              : "خطا در دریافت قابلیت‌های WordPress"}
          </p>
        ) : !cap ? (
          <div className="rounded-lg border border-dashed p-4 text-xs text-muted-foreground">
            هنوز کشف قابلیت برای این سایت انجام نشده است. با دکمه «کشف قابلیت‌ها» وضعیت REST API و
            Rank Math را بررسی کنید.
          </div>
        ) : (
          <div className="space-y-3 rounded-xl border p-4 text-xs">
            <div className="grid grid-cols-2 gap-3">
              <CapabilityRow label="نسخه WordPress" value={cap.wp_version ?? "نامشخص"} />
              <CapabilityRow
                label="آخرین کشف"
                value={cap.discovered_at ? faDate(cap.discovered_at) : "ثبت نشده"}
              />
              <CapabilityBool label="REST API در دسترس" ok={cap.rest_api_available} />
              <CapabilityBool label="پشتیبانی از گوتنبرگ" ok={cap.gutenberg_supported} />
              <CapabilityBool label="شناسایی Rank Math" ok={cap.rankmath_detected} />
              <CapabilityRow
                label="حالت تبلیغ‌شده Rank Math"
                value={RANKMATH_MODE_LABELS[cap.rankmath_advertised_mode]}
              />
              <CapabilityBool
                label="تأیید نوشتن Rank Math (Read-back)"
                ok={cap.rankmath_write_verified}
              />
              <CapabilityBool
                label="تأیید متای همبستگی ICPE"
                ok={cap.icpe_correlation_meta_verified}
              />
            </div>

            <div className="flex flex-wrap items-center gap-2 border-t pt-2 text-[11px] text-muted-foreground">
              <StatusBadge tone={cap.rankmath_write_verified ? "success" : "warning"}>
                {cap.rankmath_write_verified
                  ? "نوشتن Rank Math با Read-back تأیید شده"
                  : "نوشتن Rank Math هنوز با Read-back تأیید نشده"}
              </StatusBadge>
              <span>آپلود رسانه باینری در V1 غیرفعال است (موکول به CP-05).</span>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

function CapabilityRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="space-y-0.5">
      <p className="text-[11px] text-muted-foreground">{label}</p>
      <p className="font-medium">{value}</p>
    </div>
  );
}

function CapabilityBool({ label, ok }: { label: string; ok: boolean }) {
  return (
    <div className="flex items-center gap-1.5">
      {ok ? (
        <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
      ) : (
        <XCircle className="h-4 w-4 shrink-0 text-muted-foreground" />
      )}
      <span>{label}</span>
    </div>
  );
}
