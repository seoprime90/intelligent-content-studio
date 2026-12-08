import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  History,
  Loader2,
  RefreshCw,
  Send,
  ShieldAlert,
  Wrench,
} from "lucide-react";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { StatusTone } from "@/config/lifecycle";
import { useAuth } from "@/features/auth/useAuth";
import {
  IcpeApiError,
  icpeClient,
  type WordPressPostMappingDto,
  type WordPressPreflightReportDto,
  type WordPressSyncJobDto,
} from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";

const JOB_STATUS_META: Record<string, { label: string; tone: StatusTone }> = {
  queued: { label: "در صف اجرا", tone: "neutral" },
  running: { label: "در حال اجرا", tone: "warning" },
  preflight_failed: { label: "خطای پیش‌نیازها", tone: "danger" },
  draft_created: { label: "پیش‌نویس ایجاد شد", tone: "info" },
  partial_failure: { label: "خطای جزئی سئو (پیش‌نویس ذخیره شد)", tone: "warning" },
  completed: { label: "تکمیل شده", tone: "success" },
  requires_attention: { label: "نیازمند بررسی دستی", tone: "danger" },
  failed: { label: "ناموفق", tone: "danger" },
  cancelled: { label: "لغو شده", tone: "neutral" },
};

const MAPPING_STATUS_META: Record<string, { label: string; tone: StatusTone }> = {
  pending: { label: "در انتظار", tone: "neutral" },
  draft_created: { label: "پیش‌نویس ایجاد شده", tone: "info" },
  partial_seo_failed: { label: "خطای همگام‌سازی سئو", tone: "warning" },
  synced: { label: "همگام‌سازی کامل", tone: "success" },
  requires_attention: { label: "نیازمند بررسی دستی", tone: "danger" },
  failed: { label: "ناموفق", tone: "danger" },
};

export function WordPressPublishPanel({
  projectId,
  siteId,
}: {
  projectId: string;
  siteId: string;
}) {
  const { activeTenant } = useAuth();
  const queryClient = useQueryClient();
  const role = activeTenant?.role ?? "viewer";
  const canPublish = role === "owner" || role === "admin" || role === "editor";

  const [preflight, setPreflight] = useState<WordPressPreflightReportDto | null>(null);
  const [showHtmlPreview, setShowHtmlPreview] = useState(false);
  const [confirmDraftOnly, setConfirmDraftOnly] = useState(false);
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [attachPostId, setAttachPostId] = useState("");
  const [resolveNote, setResolveNote] = useState("");
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);

  const mappingQuery = useQuery({
    queryKey: ["wp-mapping", projectId],
    queryFn: async (): Promise<WordPressPostMappingDto | null> => {
      try {
        return await icpeClient.getWordPressMapping(projectId);
      } catch (err) {
        if (err instanceof IcpeApiError && err.status === 404) {
          return null;
        }
        throw err;
      }
    },
  });

  const jobsQuery = useQuery({
    queryKey: ["wp-jobs", siteId, projectId],
    queryFn: async () => {
      const all = await icpeClient.listSiteWordPressJobs(siteId);
      return all.filter((j) => j.project_id === projectId);
    },
    refetchInterval: (query) => {
      const items = query.state.data ?? [];
      return items.some((j) => j.status === "queued" || j.status === "running") ? 3000 : false;
    },
  });

  const projectJobs = jobsQuery.data ?? [];
  const activeJobId = selectedJobId ?? projectJobs[0]?.id ?? null;

  const jobDetailQuery = useQuery({
    queryKey: ["wp-job-detail", activeJobId],
    enabled: activeJobId !== null,
    queryFn: () => icpeClient.getWordPressJob(activeJobId!),
    refetchInterval: (query) => {
      const st = query.state.data?.status;
      return st === "queued" || st === "running" ? 3000 : false;
    },
  });

  const activeJob: WordPressSyncJobDto | null =
    jobDetailQuery.data ?? projectJobs.find((j) => j.id === activeJobId) ?? null;

  const refreshWordPressState = async (newJobId?: string) => {
    if (newJobId) setSelectedJobId(newJobId);
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["wp-mapping", projectId] }),
      queryClient.invalidateQueries({ queryKey: ["wp-jobs", siteId, projectId] }),
      queryClient.invalidateQueries({ queryKey: ["wp-job-detail"] }),
    ]);
  };

  const handleRunPreflight = async () => {
    setBusyAction("preflight");
    setNotice(null);
    try {
      const report = await icpeClient.runWordPressPreflight(projectId);
      setPreflight(report);
      setNotice({
        ok: report.ok,
        text: report.ok
          ? "بررسی پیش‌نیازهای WordPress با موفقیت تأیید شد."
          : "بررسی پیش‌نیازها با خطای مسدودکننده مواجه شد.",
      });
    } catch (err) {
      setNotice({
        ok: false,
        text: err instanceof Error ? err.message : "خطا در اجرای Preflight",
      });
    } finally {
      setBusyAction(null);
    }
  };

  const handleCreateDraft = async () => {
    if (!confirmDraftOnly) return;
    setBusyAction("create_draft");
    setNotice(null);
    try {
      const job = await icpeClient.createWordPressDraft(projectId, confirmDraftOnly);
      await refreshWordPressState(job.id);
      setNotice({ ok: true, text: "کار ایجاد پیش‌نویس در WordPress در صف قرار گرفت." });
    } catch (err) {
      setNotice({
        ok: false,
        text: err instanceof Error ? err.message : "خطا در ثبت درخواست ایجاد پیش‌نویس",
      });
    } finally {
      setBusyAction(null);
    }
  };

  const handleUpdateDraft = async (wpPostId: string) => {
    if (!confirmDraftOnly) return;
    setBusyAction("update_draft");
    setNotice(null);
    try {
      const job = await icpeClient.updateWordPressDraft(projectId, wpPostId, confirmDraftOnly);
      await refreshWordPressState(job.id);
      setNotice({ ok: true, text: "کار به‌روزرسانی پیش‌نویس در صف قرار گرفت." });
    } catch (err) {
      setNotice({
        ok: false,
        text: err instanceof Error ? err.message : "خطا در ثبت درخواست به‌روزرسانی پیش‌نویس",
      });
    } finally {
      setBusyAction(null);
    }
  };

  const handleSyncSeo = async () => {
    if (!confirmDraftOnly) return;
    setBusyAction("seo_sync");
    setNotice(null);
    try {
      const job = await icpeClient.syncWordPressSeo(projectId);
      await refreshWordPressState(job.id);
      setNotice({
        ok: true,
        text: "همگام‌سازی متای Rank Math (بدون تغییر متن یا وضعیت پیش‌نویس) در صف قرار گرفت.",
      });
    } catch (err) {
      setNotice({
        ok: false,
        text: err instanceof Error ? err.message : "خطا در ثبت همگام‌سازی سئو",
      });
    } finally {
      setBusyAction(null);
    }
  };

  const handleRetryJob = async (jobId: string) => {
    if (!confirmDraftOnly) return;
    setBusyAction("retry");
    setNotice(null);
    try {
      const job = await icpeClient.retryWordPressJob(jobId);
      await refreshWordPressState(job.id);
      setNotice({ ok: true, text: "تلاش مجدد کار همگام‌سازی در صف قرار گرفت." });
    } catch (err) {
      setNotice({
        ok: false,
        text: err instanceof Error ? err.message : "خطا در تلاش مجدد کار",
      });
    } finally {
      setBusyAction(null);
    }
  };

  const handleResolveJob = async (
    jobId: string,
    action: "attach_existing" | "confirm_no_remote_draft",
  ) => {
    setBusyAction(action);
    setNotice(null);
    try {
      const job = await icpeClient.resolveWordPressJob(jobId, {
        action,
        ...(action === "attach_existing" ? { wp_post_id: attachPostId.trim() } : {}),
        ...(resolveNote.trim() ? { note: resolveNote.trim() } : {}),
      });
      await refreshWordPressState(job.id);
      setAttachPostId("");
      setResolveNote("");
      setNotice({ ok: true, text: "وضعیت کار نیازمند بررسی با موفقیت تعیین تکلیف شد." });
    } catch (err) {
      setNotice({
        ok: false,
        text: err instanceof Error ? err.message : "خطا در تعیین تکلیف دستی کار",
      });
    } finally {
      setBusyAction(null);
    }
  };

  const mapping = mappingQuery.data ?? null;
  const partialFailureJob = projectJobs.find((j) => j.status === "partial_failure") ?? null;
  const attentionJob = projectJobs.find((j) => j.status === "requires_attention") ?? null;

  return (
    <SectionCard
      title="تحویل پیش‌نویس به WordPress و همگام‌سازی Rank Math"
      description="بررسی پیش‌نیازها، ارسال فقط به‌صورت پیش‌نویس (Draft-only)، ردیابی صف اجرا و بازیابی خطاها."
      actions={
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={busyAction !== null}
          onClick={handleRunPreflight}
        >
          {busyAction === "preflight" ? (
            <Loader2 className="me-1 h-4 w-4 animate-spin" />
          ) : (
            <RefreshCw className="me-1 h-4 w-4" />
          )}
          بررسی پیش‌نیازهای انتشار (Preflight)
        </Button>
      }
    >
      <div className="space-y-4">
        {notice && (
          <div
            className={`rounded-lg border px-3 py-2 text-xs ${
              notice.ok
                ? "border-emerald-200 bg-emerald-50 text-emerald-900"
                : "border-destructive/40 bg-destructive/5 text-destructive"
            }`}
          >
            {notice.text}
          </div>
        )}

        {/* 1. Preflight Report */}
        {preflight && (
          <div className="space-y-3 rounded-xl border p-4 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <StatusBadge tone={preflight.ok ? "success" : "danger"}>
                  {preflight.ok ? "Preflight تأیید شد" : "Preflight مسدود شد"}
                </StatusBadge>
                <span className="text-muted-foreground">
                  {faNumber(preflight.block_count)} بلوک گوتنبرگ • {faNumber(preflight.word_count)}{" "}
                  کلمه • زبان {preflight.language}
                </span>
              </div>
              {preflight.serialized_html_preview && (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => setShowHtmlPreview((v) => !v)}
                >
                  {showHtmlPreview ? "بستن پیش‌نمایش HTML" : "نمایش پیش‌نمایش گوتنبرگ"}
                </Button>
              )}
            </div>

            {preflight.blocking_errors.length > 0 && (
              <div className="space-y-1 rounded-lg border border-destructive/30 bg-destructive/5 p-3">
                <p className="font-semibold text-destructive">خطاهای مسدودکننده:</p>
                {preflight.blocking_errors.map((err, idx) => (
                  <p key={`${err.code}-${idx}`} className="text-destructive">
                    • [{err.code}] {err.message}
                    {err.field ? ` (${err.field})` : ""}
                  </p>
                ))}
                {preflight.blocking_errors.some((e) =>
                  [
                    "media_asset_not_found",
                    "media_asset_not_ready",
                    "media_not_synced_to_wordpress",
                    "wp_media_requires_attention",
                    "wp_media_upload_unsupported",
                  ].includes(e.code),
                ) && (
                  <p className="pt-1">
                    <a
                      href="/media"
                      className="inline-flex items-center gap-1 font-medium text-primary underline"
                    >
                      مدیریت و همگام‌سازی تصاویر در کتابخانه رسانه
                    </a>
                  </p>
                )}
              </div>
            )}

            {preflight.warnings.length > 0 && (
              <div className="space-y-1 rounded-lg border border-amber-200 bg-amber-50 p-3 text-amber-900">
                <p className="font-semibold">هشدارها:</p>
                {preflight.warnings.map((w, idx) => (
                  <p key={`${w.code}-${idx}`}>
                    • [{w.code}] {w.message}
                  </p>
                ))}
              </div>
            )}

            {showHtmlPreview && (
              <pre
                dir="ltr"
                className="max-h-52 overflow-auto rounded-lg border bg-muted/40 p-3 text-[11px]"
              >
                {preflight.serialized_html_preview}
              </pre>
            )}
          </div>
        )}

        {/* 2. Existing Mapping & Draft-Only Approval Controls */}
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="space-y-3 rounded-xl border p-4">
            <h3 className="text-sm font-semibold">وضعیت نگاشت پیش‌نویس WordPress</h3>
            {mapping ? (
              <div className="space-y-2 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusBadge tone={MAPPING_STATUS_META[mapping.sync_status]?.tone ?? "neutral"}>
                    {MAPPING_STATUS_META[mapping.sync_status]?.label ?? mapping.sync_status}
                  </StatusBadge>
                  <span className="font-mono text-muted-foreground">
                    WP Post #{mapping.wp_post_id} ({mapping.requested_status})
                  </span>
                  {mapping.remote_status && (
                    <span className="text-muted-foreground">
                      وضعیت در وردپرس: {mapping.remote_status}
                    </span>
                  )}
                </div>
                <p className="text-muted-foreground">
                  نسخه مقاله: {faNumber(mapping.article_version)} • نسخه سئو:{" "}
                  {faNumber(mapping.seo_version)}
                  {mapping.last_synced_at
                    ? ` • آخرین همگام‌سازی: ${faDate(mapping.last_synced_at)}`
                    : ""}
                </p>
                <div className="flex flex-wrap gap-3">
                  {mapping.wp_edit_url && (
                    <a
                      href={mapping.wp_edit_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-primary underline"
                    >
                      ویرایش پیش‌نویس در وردپرس
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                  {mapping.wp_preview_url && (
                    <a
                      href={mapping.wp_preview_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-primary underline"
                    >
                      پیش‌نمایش در وردپرس
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                </div>
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">
                هنوز پیش‌نویسی برای این پروژه در WordPress ثبت نشده است.
              </p>
            )}
          </div>

          <div className="space-y-3 rounded-xl border p-4">
            <h3 className="text-sm font-semibold">تأیید انسانی و ارسال فقط به‌صورت پیش‌نویس</h3>
            {canPublish ? (
              <div className="space-y-3">
                <div className="flex items-start gap-2">
                  <Checkbox
                    id="wp-confirm-draft-only"
                    checked={confirmDraftOnly}
                    onCheckedChange={(v) => setConfirmDraftOnly(Boolean(v))}
                  />
                  <Label htmlFor="wp-confirm-draft-only" className="text-xs leading-relaxed">
                    تأیید می‌کنم ارسال پیش‌نویس و همگام‌سازی متای سئوی Rank Math فقط پیش‌نویس
                    (`draft`) را در وردپرس ایجاد یا ویرایش کند و انتشار عمومی انجام نشود.
                  </Label>
                </div>

                <div className="flex flex-wrap gap-2">
                  {!mapping ? (
                    <Button
                      type="button"
                      size="sm"
                      disabled={
                        busyAction !== null ||
                        !confirmDraftOnly ||
                        (preflight !== null && !preflight.ok)
                      }
                      onClick={handleCreateDraft}
                    >
                      {busyAction === "create_draft" ? (
                        <Loader2 className="me-1 h-4 w-4 animate-spin" />
                      ) : (
                        <Send className="me-1 h-4 w-4" />
                      )}
                      ایجاد پیش‌نویس در وردپرس
                    </Button>
                  ) : (
                    <>
                      <Button
                        type="button"
                        size="sm"
                        disabled={
                          busyAction !== null ||
                          !confirmDraftOnly ||
                          (preflight !== null && !preflight.ok)
                        }
                        onClick={() => handleUpdateDraft(mapping.wp_post_id)}
                      >
                        {busyAction === "update_draft" ? (
                          <Loader2 className="me-1 h-4 w-4 animate-spin" />
                        ) : (
                          <Send className="me-1 h-4 w-4" />
                        )}
                        به‌روزرسانی پیش‌نویس موجود
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={busyAction !== null || !confirmDraftOnly}
                        onClick={handleSyncSeo}
                      >
                        {busyAction === "seo_sync" ? (
                          <Loader2 className="me-1 h-4 w-4 animate-spin" />
                        ) : (
                          <RefreshCw className="me-1 h-4 w-4" />
                        )}
                        همگام‌سازی مجدد سئو (Rank Math)
                      </Button>
                    </>
                  )}
                </div>
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">
                نقش فعلی شما (`{role}`) فقط اجازه مشاهده وضعیت انتشار را دارد.
              </p>
            )}
          </div>
        </div>

        {/* 3. partial_seo_failed Recovery UI */}
        {(mapping?.sync_status === "partial_seo_failed" || partialFailureJob !== null) && (
          <div className="space-y-2 rounded-xl border border-amber-300 bg-amber-50 p-4 text-xs text-amber-950">
            <div className="flex items-center gap-2 font-semibold">
              <AlertTriangle className="h-4 w-4 text-amber-700" />
              پیش‌نویس WordPress ذخیره شد، اما همگام‌سازی متای Rank Math کامل نشد
            </div>
            <p>
              {mapping?.seo_sync_error ??
                partialFailureJob?.error_message ??
                "متای Rank Math در بررسی Read-back تأیید نشد. می‌توانید پس از فعال‌سازی register_post_meta برای ۵ فیلد اصلی Rank Math، بدون ایجاد پیش‌نویس تکراری همگام‌سازی سئو را دوباره اجرا کنید."}
            </p>
            {canPublish && (
              <div className="pt-1">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busyAction !== null || !confirmDraftOnly}
                  onClick={() =>
                    partialFailureJob ? handleRetryJob(partialFailureJob.id) : handleSyncSeo()
                  }
                >
                  <RefreshCw className="me-1 h-4 w-4" />
                  تلاش مجدد همگام‌سازی سئو (بدون پیش‌نویس تکراری)
                </Button>
              </div>
            )}
          </div>
        )}

        {/* 4. requires_attention Recovery UI */}
        {attentionJob && (
          <div className="space-y-3 rounded-xl border border-destructive/40 bg-destructive/5 p-4 text-xs">
            <div className="flex items-center gap-2 font-semibold text-destructive">
              <ShieldAlert className="h-4 w-4" />
              نیازمند بررسی دستی ({attentionJob.error_code ?? "requires_attention"})
            </div>
            <p className="text-destructive">
              {attentionJob.error_message ??
                "نتیجه درخواست WordPress نامشخص یا مغایر با وضعیت قبلی است. قبل از ارسال مجدد وضعیت را در وردپرس بررسی کنید."}
            </p>
            {canPublish && (
              <div className="space-y-2 rounded-lg border bg-background p-3">
                <div className="grid gap-2 sm:grid-cols-2">
                  <div className="space-y-1">
                    <Label htmlFor="wp-attach-post-id">شناسه پست موجود در وردپرس (عددی)</Label>
                    <Input
                      id="wp-attach-post-id"
                      dir="ltr"
                      value={attachPostId}
                      onChange={(e) => setAttachPostId(e.target.value)}
                      placeholder="مثلاً 777"
                    />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="wp-resolve-note">توضیح بررسی دستی (اختیاری)</Label>
                    <Input
                      id="wp-resolve-note"
                      value={resolveNote}
                      onChange={(e) => setResolveNote(e.target.value)}
                      placeholder="نتیجه بررسی در پنل وردپرس…"
                    />
                  </div>
                </div>
                <div className="flex flex-wrap gap-2 pt-1">
                  <Button
                    type="button"
                    size="sm"
                    disabled={busyAction !== null || !/^\d+$/.test(attachPostId.trim())}
                    onClick={() => handleResolveJob(attentionJob.id, "attach_existing")}
                  >
                    <Wrench className="me-1 h-4 w-4" />
                    اتصال به پیش‌نویس موجود در وردپرس
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={busyAction !== null}
                    onClick={() => handleResolveJob(attentionJob.id, "confirm_no_remote_draft")}
                  >
                    <CheckCircle2 className="me-1 h-4 w-4" />
                    تأیید نبود پیش‌نویس در وردپرس
                  </Button>
                </div>
              </div>
            )}
          </div>
        )}

        {/* 5. Sync Job Timeline & Status Visibility */}
        <div className="space-y-3 rounded-xl border p-4">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-1.5 text-sm font-semibold">
              <History className="h-4 w-4" />
              تاریخچه و خط زمانی کارهای همگام‌سازی WordPress
            </h3>
            {jobsQuery.isFetching && (
              <span className="text-[11px] text-muted-foreground">در حال به‌روزرسانی…</span>
            )}
          </div>

          {projectJobs.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              هنوز کار همگام‌سازی برای این پروژه ثبت نشده است.
            </p>
          ) : (
            <div className="grid gap-3 lg:grid-cols-2">
              <div className="space-y-1.5">
                {projectJobs.map((job) => {
                  const meta = JOB_STATUS_META[job.status] ?? {
                    label: job.status,
                    tone: "neutral" as const,
                  };
                  const isSelected = activeJob?.id === job.id;
                  return (
                    <button
                      key={job.id}
                      type="button"
                      onClick={() => setSelectedJobId(job.id)}
                      className={`flex w-full items-center justify-between rounded-lg border px-3 py-2 text-start text-xs transition-colors ${
                        isSelected ? "border-primary bg-primary/5" : "hover:bg-muted/40"
                      }`}
                    >
                      <div className="space-y-0.5">
                        <p className="font-medium">
                          {job.job_type} • نسخه مقاله {faNumber(job.article_version)}
                        </p>
                        <p className="text-muted-foreground">
                          {faDate(job.created_at)}
                          {job.wp_post_id ? ` • WP #${job.wp_post_id}` : ""}
                        </p>
                      </div>
                      <StatusBadge tone={meta.tone}>{meta.label}</StatusBadge>
                    </button>
                  );
                })}
              </div>

              <div className="space-y-2 rounded-lg border bg-muted/20 p-3 text-xs">
                {activeJob ? (
                  <>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold">
                        رویدادهای کار {activeJob.id.slice(0, 12)}
                      </span>
                      {canPublish &&
                        (activeJob.status === "failed" ||
                          activeJob.status === "partial_failure") && (
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={busyAction !== null || !confirmDraftOnly}
                            onClick={() => handleRetryJob(activeJob.id)}
                          >
                            <RefreshCw className="me-1 h-3.5 w-3.5" />
                            تلاش مجدد
                          </Button>
                        )}
                    </div>
                    {activeJob.events.length === 0 ? (
                      <p className="text-muted-foreground">هنوز رویدادی ثبت نشده است.</p>
                    ) : (
                      <ol className="space-y-1.5 border-s ps-3">
                        {activeJob.events.map((ev) => (
                          <li key={ev.id} className="space-y-0.5">
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-medium">{ev.step}</span>
                              <span className="text-[11px] text-muted-foreground">
                                {ev.status} • {faDate(ev.created_at)}
                              </span>
                            </div>
                          </li>
                        ))}
                      </ol>
                    )}
                  </>
                ) : (
                  <p className="text-muted-foreground">
                    یک کار را برای مشاهده رویدادها انتخاب کنید.
                  </p>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </SectionCard>
  );
}
