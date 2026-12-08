import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Loader2, RefreshCw, ShieldAlert, Upload, Wrench } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { StatusBadge } from "@/components/common/StatusBadge";
import {
  icpeClient,
  type MediaAssetDto,
  type WordPressMediaMappingDto,
} from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";
import { mediaKeys } from "./mediaKeys";
import {
  WP_MEDIA_JOB_STATUS_META,
  WP_MEDIA_SYNC_STATUS_META,
  formatMediaError,
} from "./mediaLabels";

const MAX_WP_POLLS = 40;

interface WordPressMediaSyncSectionProps {
  asset: MediaAssetDto;
  siteId: string | null;
  canEdit: boolean;
}

export function WordPressMediaSyncSection({
  asset,
  siteId,
  canEdit,
}: WordPressMediaSyncSectionProps) {
  const queryClient = useQueryClient();
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [jobPollCount, setJobPollCount] = useState(0);
  const [mappingPollCount, setMappingPollCount] = useState(0);
  const [attachMediaId, setAttachMediaId] = useState("");
  const [resolveNote, setResolveNote] = useState("");
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const inFlightRef = useRef(false);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);

  const mappingsQuery = useQuery({
    queryKey: siteId ? mediaKeys.wpMappings(siteId) : ["icpe", "wp-media-mappings", "none"],
    enabled: Boolean(siteId),
    queryFn: async () => {
      setMappingPollCount((c) => c + 1);
      return icpeClient.listSiteWordPressMediaMappings(siteId!);
    },
    refetchInterval: (query) => {
      if (!siteId || activeJobId !== null || mappingPollCount >= MAX_WP_POLLS) return false;
      const list = query.state.data ?? [];
      const mine = list.find((m) => m.media_asset_id === asset.id);
      if (mine && (mine.sync_status === "pending" || mine.sync_status === "uploading")) {
        return 3000;
      }
      return false;
    },
  });

  const mappingFromDetail = asset.wordpress_mappings.find((m) => m.site_id === siteId) ?? null;
  const mappingFromSite: WordPressMediaMappingDto | null =
    (mappingsQuery.data ?? []).find((m) => m.media_asset_id === asset.id) ?? mappingFromDetail;

  const jobQuery = useQuery({
    queryKey: activeJobId ? mediaKeys.wpJob(activeJobId) : ["icpe", "wp-media-job", "none"],
    enabled: activeJobId !== null && jobPollCount < MAX_WP_POLLS,
    queryFn: async () => {
      setJobPollCount((c) => c + 1);
      return icpeClient.getWordPressMediaJob(activeJobId!);
    },
    refetchInterval: (query) => {
      if (jobPollCount >= MAX_WP_POLLS) return false;
      const st = query.state.data?.status;
      return st === "queued" || st === "running" ? 3000 : false;
    },
  });

  const activeJob = jobQuery.data ?? null;

  useEffect(() => {
    if (!activeJob || !siteId) return;
    if (
      activeJob.status === "completed" ||
      activeJob.status === "requires_attention" ||
      activeJob.status === "failed" ||
      activeJob.status === "cancelled"
    ) {
      void queryClient.invalidateQueries({ queryKey: mediaKeys.wpMappings(siteId) });
      void queryClient.invalidateQueries({ queryKey: mediaKeys.detail(asset.id) });
    }
  }, [activeJob, siteId, asset.id, queryClient]);

  if (!siteId) {
    return (
      <p className="text-xs text-muted-foreground">
        برای مشاهده یا همگام‌سازی با وردپرس، ابتدا یک سایت فعال انتخاب کنید.
      </p>
    );
  }

  const refreshAll = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: mediaKeys.wpMappings(siteId) }),
      queryClient.invalidateQueries({ queryKey: mediaKeys.detail(asset.id) }),
      queryClient.invalidateQueries({ queryKey: ["wp-preflight"] }),
    ]);
  };

  const handleEnqueueUpload = async () => {
    if (inFlightRef.current || busyAction !== null) return;
    inFlightRef.current = true;
    setBusyAction("upload");
    setNotice(null);
    setJobPollCount(0);
    setMappingPollCount(0);
    try {
      const job = await icpeClient.enqueueWordPressMediaUpload(siteId, asset.id);
      setActiveJobId(job.id);
      setNotice({ ok: true, text: "درخواست ارسال به کتابخانه رسانه وردپرس ثبت شد." });
      await refreshAll();
    } catch (err) {
      setNotice({ ok: false, text: formatMediaError(err) });
    } finally {
      inFlightRef.current = false;
      setBusyAction(null);
    }
  };

  const handleRetryFailedJob = async () => {
    if (inFlightRef.current || busyAction !== null) return;
    inFlightRef.current = true;
    setBusyAction("retry");
    setNotice(null);
    setJobPollCount(0);
    setMappingPollCount(0);
    try {
      const job =
        activeJob && activeJob.status === "failed"
          ? await icpeClient.retryWordPressMediaJob(activeJob.id)
          : await icpeClient.enqueueWordPressMediaUpload(siteId, asset.id);
      setActiveJobId(job.id);
      setNotice({ ok: true, text: "ارسال مجدد در صف قرار گرفت." });
      await refreshAll();
    } catch (err) {
      setNotice({ ok: false, text: formatMediaError(err) });
    } finally {
      inFlightRef.current = false;
      setBusyAction(null);
    }
  };

  const handleResolve = async (action: "attach_existing" | "confirm_no_remote_media") => {
    if (!mappingFromSite || inFlightRef.current || busyAction !== null) return;
    inFlightRef.current = true;
    setBusyAction(action);
    setNotice(null);
    try {
      await icpeClient.resolveWordPressMediaMapping(mappingFromSite.id, {
        action,
        wp_media_id: action === "attach_existing" ? attachMediaId.trim() : undefined,
        note: resolveNote.trim() || undefined,
      });
      setAttachMediaId("");
      setResolveNote("");
      setNotice({
        ok: true,
        text:
          action === "attach_existing"
            ? "شناسه رسانه وردپرس تأیید و نگاشت همگام‌سازی شد."
            : "عدم وجود رسانه در وردپرس ثبت شد؛ اکنون می‌توانید دوباره ارسال کنید.",
      });
      await refreshAll();
    } catch (err) {
      setNotice({ ok: false, text: formatMediaError(err) });
    } finally {
      inFlightRef.current = false;
      setBusyAction(null);
    }
  };

  const statusMeta = mappingFromSite
    ? WP_MEDIA_SYNC_STATUS_META[mappingFromSite.sync_status]
    : { label: "همگام‌سازی نشده", tone: "neutral" as const };

  const isInProgress =
    mappingFromSite?.sync_status === "pending" ||
    mappingFromSite?.sync_status === "uploading" ||
    activeJob?.status === "queued" ||
    activeJob?.status === "running";

  return (
    <div className="space-y-3 rounded-lg border bg-muted/20 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium">همگام‌سازی با وردپرس</span>
        <StatusBadge tone={statusMeta.tone}>{statusMeta.label}</StatusBadge>
      </div>

      {mappingFromSite?.sync_status === "synced" && (
        <div className="space-y-1 text-xs text-muted-foreground">
          <div className="flex items-center gap-1.5 text-foreground">
            <CheckCircle2 className="size-3.5 text-emerald-600" />
            <span>شناسه رسانه وردپرس: {faNumber(Number(mappingFromSite.wp_media_id ?? 0))}</span>
          </div>
          {mappingFromSite.wp_source_url && (
            <p className="truncate font-mono text-[11px]" dir="ltr">
              {mappingFromSite.wp_source_url}
            </p>
          )}
          {mappingFromSite.last_synced_at && (
            <p>آخرین همگام‌سازی: {faDate(mappingFromSite.last_synced_at)}</p>
          )}
        </div>
      )}

      {activeJob && (
        <div className="flex items-center justify-between rounded border bg-background px-2.5 py-1.5 text-xs">
          <span>وضعیت کار همگام‌سازی</span>
          <StatusBadge tone={WP_MEDIA_JOB_STATUS_META[activeJob.status].tone}>
            {WP_MEDIA_JOB_STATUS_META[activeJob.status].label}
          </StatusBadge>
        </div>
      )}

      {mappingFromSite?.sync_status === "failed" && mappingFromSite.last_error && (
        <Alert variant="destructive">
          <AlertTitle>خطا در ارسال به وردپرس</AlertTitle>
          <AlertDescription className="text-xs">{mappingFromSite.last_error}</AlertDescription>
        </Alert>
      )}

      {mappingFromSite?.sync_status === "requires_attention" && (
        <div className="space-y-3 rounded-md border border-destructive/40 bg-destructive/5 p-3">
          <div className="flex items-start gap-2 text-xs text-destructive">
            <ShieldAlert className="mt-0.5 size-4 shrink-0" />
            <div className="space-y-1">
              <p className="font-medium">نیازمند بررسی دستی (بدون تلاش مجدد خودکار)</p>
              <p>
                نتیجه ارسال قبلی به وردپرس نامشخص بود. برای جلوگیری از ثبت تصویر تکراری، ارسال
                خودکار مجدد انجام نمی‌شود.
              </p>
              {mappingFromSite.last_error && (
                <p className="text-muted-foreground">{mappingFromSite.last_error}</p>
              )}
            </div>
          </div>

          {canEdit && (
            <div className="space-y-2">
              <div className="space-y-1">
                <Label htmlFor="wp-attach-media-id" className="text-xs">
                  شناسه عددی رسانه موجود در وردپرس
                </Label>
                <Input
                  id="wp-attach-media-id"
                  dir="ltr"
                  value={attachMediaId}
                  onChange={(e) => setAttachMediaId(e.target.value)}
                  placeholder="مثال: 901"
                  className="h-8 text-xs"
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="wp-resolve-note" className="text-xs">
                  یادداشت بررسی (اختیاری)
                </Label>
                <Input
                  id="wp-resolve-note"
                  value={resolveNote}
                  onChange={(e) => setResolveNote(e.target.value)}
                  placeholder="توضیح بررسی دستی…"
                  className="h-8 text-xs"
                />
              </div>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  size="sm"
                  disabled={busyAction !== null || !/^\d+$/.test(attachMediaId.trim())}
                  onClick={() => void handleResolve("attach_existing")}
                >
                  <Wrench className="size-3.5" />
                  اتصال به رسانه موجود
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busyAction !== null}
                  onClick={() => void handleResolve("confirm_no_remote_media")}
                >
                  تأیید نبود رسانه در وردپرس
                </Button>
              </div>
            </div>
          )}
        </div>
      )}

      {canEdit && asset.status === "ready" && (
        <div className="flex flex-wrap items-center gap-2">
          {(!mappingFromSite || mappingFromSite.sync_status === "pending") && !isInProgress && (
            <Button
              type="button"
              size="sm"
              disabled={busyAction !== null}
              onClick={() => void handleEnqueueUpload()}
            >
              {busyAction === "upload" ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Upload className="size-3.5" />
              )}
              ارسال به وردپرس
            </Button>
          )}

          {mappingFromSite?.sync_status === "failed" && !isInProgress && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busyAction !== null}
              onClick={() => void handleRetryFailedJob()}
            >
              {busyAction === "retry" ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <RefreshCw className="size-3.5" />
              )}
              تلاش مجدد
            </Button>
          )}

          {isInProgress && (
            <div className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" />
              <span>در حال همگام‌سازی با وردپرس…</span>
            </div>
          )}
        </div>
      )}

      {notice && (
        <p className={`text-xs ${notice.ok ? "text-emerald-600" : "text-destructive"}`}>
          {notice.text}
        </p>
      )}
    </div>
  );
}
