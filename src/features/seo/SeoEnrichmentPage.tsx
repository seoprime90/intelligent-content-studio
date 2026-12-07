import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertCircle,
  CheckCircle2,
  ExternalLink,
  Link2,
  Loader2,
  Plus,
  SearchCheck,
  Send,
  ShieldCheck,
  Sparkles,
  Trash2,
  XCircle,
} from "lucide-react";
import { EmptyState } from "@/components/common/EmptyState";
import { PageHeader } from "@/components/common/PageHeader";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { StatusTone } from "@/config/lifecycle";
import { useAuth } from "@/features/auth/useAuth";
import { SiteHydrationGate, useSites } from "@/features/keywords/SiteContext";
import { SiteSelector } from "@/features/keywords/SiteSelector";
import { WordPressPublishPanel } from "@/features/wordpress/WordPressPublishPanel";
import {
  IcpeApiError,
  icpeClient,
  type ArticleDto,
  type ArticleSeoEnrichmentDto,
  type ContentProjectDto,
  type LinkApprovalStatus,
  type LinkOrigin,
  type SeoEnrichmentStatus,
  type SeoValidationReportDto,
} from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";

const SEO_STATUS_META: Record<SeoEnrichmentStatus, { label: string; tone: StatusTone }> = {
  draft: { label: "پیش‌نویس", tone: "neutral" },
  pending_approval: { label: "در انتظار تأیید", tone: "warning" },
  approved: { label: "تأیید شده", tone: "success" },
  rejected: { label: "رد شده", tone: "danger" },
};

const LINK_APPROVAL_META: Record<LinkApprovalStatus, { label: string; tone: StatusTone }> = {
  auto_approved: { label: "تأیید خودکار", tone: "success" },
  approved: { label: "تأییدشده", tone: "success" },
  pending: { label: "در انتظار بررسی", tone: "warning" },
  rejected: { label: "ردشده", tone: "danger" },
};

const LINK_ORIGIN_LABELS: Record<LinkOrigin, string> = {
  deterministic: "تطبیق قطعی",
  ai_suggested: "پیشنهاد هوش مصنوعی",
  curated: "منبع معتبر",
  manual: "دستی",
};

export function SeoEnrichmentPage({
  initialProjectId,
  initialArticleId,
}: {
  initialProjectId?: string | undefined;
  initialArticleId?: string | undefined;
}) {
  return (
    <SiteHydrationGate>
      <SeoEnrichmentContent
        initialProjectId={initialProjectId}
        initialArticleId={initialArticleId}
      />
    </SiteHydrationGate>
  );
}

function classifyQueryError(
  error: unknown,
  fallbackEntity: string,
): {
  title: string;
  description: string;
} {
  if (error instanceof IcpeApiError) {
    if (error.status === 404) {
      return {
        title: `${fallbackEntity} یافت نشد`,
        description: error.message,
      };
    }
    if (error.status === 401 || error.status === 403) {
      return {
        title: "خطای احراز هویت یا دسترسی",
        description: error.message || "شما مجوز دسترسی به این منبع را ندارید.",
      };
    }
    return {
      title: "خطا در ارتباط با سرور",
      description: error.message || `کد خطا: ${error.status}`,
    };
  }
  return {
    title: "خطا در ارتباط با سرور",
    description: error instanceof Error ? error.message : "خطای غیرمنتظره در دریافت اطلاعات.",
  };
}

function SeoEnrichmentContent({
  initialProjectId,
  initialArticleId,
}: {
  initialProjectId?: string | undefined;
  initialArticleId?: string | undefined;
}) {
  const { backendReachable, activeSite, activeSiteId } = useSites();
  const { activeTenant } = useAuth();
  const isBackendConnected = backendReachable;
  const canEdit = activeTenant ? ["owner", "admin", "editor"].includes(activeTenant.role) : false;
  const queryClient = useQueryClient();

  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(
    initialProjectId ?? null,
  );
  const [selectedArticleId, setSelectedArticleId] = useState<string | null>(
    initialArticleId ?? null,
  );

  const projectsQ = useQuery({
    queryKey: ["icpe", "projects", activeSiteId],
    queryFn: () => icpeClient.listProjects({ siteId: activeSiteId ?? undefined }),
    enabled: isBackendConnected && Boolean(activeSiteId),
  });

  useEffect(() => {
    if (initialProjectId) {
      setSelectedProjectId(initialProjectId);
      return;
    }
    const list = projectsQ.data ?? [];
    const preferred =
      list.find((p) => p.approved_article_id) ??
      list.find((p) => p.approved_brief_id) ??
      list[0] ??
      null;
    if (list.length > 0 && (!selectedProjectId || !list.some((p) => p.id === selectedProjectId))) {
      setSelectedProjectId(preferred?.id ?? null);
    } else if (list.length === 0) {
      setSelectedProjectId(null);
    }
  }, [initialProjectId, projectsQ.data, selectedProjectId]);

  const selectedProject: ContentProjectDto | null =
    (projectsQ.data ?? []).find((p) => p.id === selectedProjectId) ?? null;

  const articlesQ = useQuery({
    queryKey: ["icpe", "articles", selectedProjectId],
    queryFn: () => icpeClient.listArticles(selectedProjectId!),
    enabled: isBackendConnected && Boolean(selectedProjectId),
  });

  const approvedArticles = (articlesQ.data ?? []).filter((a) => a.status === "approved");

  useEffect(() => {
    if (initialArticleId && approvedArticles.some((a) => a.id === initialArticleId)) {
      setSelectedArticleId(initialArticleId);
      return;
    }
    if (
      approvedArticles.length > 0 &&
      (!selectedArticleId || !approvedArticles.some((a) => a.id === selectedArticleId))
    ) {
      const handoffArticle =
        approvedArticles.find((a) => a.id === selectedProject?.approved_article_id) ??
        approvedArticles[0];
      setSelectedArticleId(handoffArticle?.id ?? null);
    } else if (approvedArticles.length === 0) {
      setSelectedArticleId(null);
    }
  }, [initialArticleId, approvedArticles, selectedArticleId, selectedProject?.approved_article_id]);

  const selectedArticle: ArticleDto | null =
    approvedArticles.find((a) => a.id === selectedArticleId) ?? null;

  const enrichmentsQ = useQuery({
    queryKey: ["icpe", "seo-enrichments", selectedProjectId, selectedArticleId],
    queryFn: () => icpeClient.listSeoEnrichments(selectedProjectId!, selectedArticleId!),
    enabled: isBackendConnected && Boolean(selectedProjectId) && Boolean(selectedArticleId),
  });

  const trustedSourcesQ = useQuery({
    queryKey: ["icpe", "trusted-sources", activeSiteId],
    queryFn: () => icpeClient.listTrustedSources(activeSiteId!),
    enabled: isBackendConnected && Boolean(activeSiteId),
  });

  const projectsErrorInfo = projectsQ.isError
    ? classifyQueryError(projectsQ.error, "پروژه محتوا")
    : null;
  const articlesErrorInfo = articlesQ.isError ? classifyQueryError(articlesQ.error, "مقاله") : null;

  return (
    <>
      <PageHeader
        title="سئو و آماده‌سازی انتشار"
        description="غنی‌سازی متادیتای سئو، لینک‌سازی داخلی و خارجی معتبر، اسکیما JSON-LD و تأیید نهایی پیش از انتشار."
        meta={
          isBackendConnected ? (
            <StatusBadge tone="success">متصل به FastAPI</StatusBadge>
          ) : (
            <StatusBadge tone="warning">بک‌اند در دسترس نیست</StatusBadge>
          )
        }
      />

      <div className="mb-6 flex flex-col gap-3 rounded-xl border bg-card p-4 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-sm text-muted-foreground">
          {isBackendConnected
            ? "تنها نسخه‌های تأییدشده مقاله قابل غنی‌سازی سئو هستند و هر تغییر یک نسخه تغییرناپذیر جدید می‌سازد."
            : "برای مدیریت سئو و اعتبارسنجی انتشار، اتصال زنده به بک‌اند FastAPI لازم است."}
        </p>
        <SiteSelector />
      </div>

      {!isBackendConnected ? (
        <EmptyState
          icon={SearchCheck}
          title="اتصال زنده به بک‌اند برقرار نیست"
          description="غنی‌سازی سئو، پیشنهاد لینک‌ها و اعتبارسنجی اسکیما تنها در حالت اتصال زنده به FastAPI فعال است."
        />
      ) : !activeSite ? (
        <EmptyState
          icon={SearchCheck}
          title="هیچ سایت فعالی انتخاب نشده است"
          description="ابتدا یک سایت فعال انتخاب کنید."
        />
      ) : projectsQ.isLoading ? (
        <EmptyState
          icon={Loader2}
          title="در حال بارگذاری پروژه‌ها…"
          description="در حال دریافت فهرست پروژه‌های محتوا."
        />
      ) : projectsErrorInfo ? (
        <EmptyState
          icon={AlertCircle}
          title={projectsErrorInfo.title}
          description={projectsErrorInfo.description}
        >
          <Button variant="outline" onClick={() => void projectsQ.refetch()}>
            تلاش مجدد
          </Button>
        </EmptyState>
      ) : (projectsQ.data ?? []).length === 0 ? (
        <EmptyState
          icon={SearchCheck}
          title="پروژه محتوایی برای این سایت یافت نشد"
          description="ابتدا در بخش پروژه‌های محتوا یک پروژه بسازید و مقاله آن را تولید و تأیید کنید."
        />
      ) : (
        <div className="space-y-5">
          <div className="grid gap-4 rounded-xl border bg-card p-4 md:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="cp03-project-select">پروژه محتوا</Label>
              <Select
                dir="rtl"
                value={selectedProjectId ?? ""}
                onValueChange={(val) => setSelectedProjectId(val)}
              >
                <SelectTrigger id="cp03-project-select">
                  <SelectValue placeholder="انتخاب پروژه" />
                </SelectTrigger>
                <SelectContent>
                  {(projectsQ.data ?? []).map((p) => (
                    <SelectItem key={p.id} value={p.id}>
                      {p.title}{" "}
                      {p.approved_article_id ? "✓ مقاله تأییدشده" : "(بدون مقاله تأییدشده)"}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="cp03-article-select">نسخه مقاله تأییدشده</Label>
              <Select
                dir="rtl"
                value={selectedArticleId ?? ""}
                onValueChange={(val) => setSelectedArticleId(val)}
                disabled={approvedArticles.length === 0}
              >
                <SelectTrigger id="cp03-article-select">
                  <SelectValue
                    placeholder={
                      articlesQ.isLoading ? "در حال بارگذاری…" : "مقاله تأییدشده‌ای وجود ندارد"
                    }
                  />
                </SelectTrigger>
                <SelectContent>
                  {approvedArticles.map((a) => (
                    <SelectItem key={a.id} value={a.id}>
                      نسخه {faNumber(a.version)} — {a.title}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          {selectedProject && articlesQ.isLoading ? (
            <EmptyState
              icon={Loader2}
              title="در حال بارگذاری مقالات…"
              description="در حال دریافت نسخه‌های تأییدشده مقاله."
            />
          ) : selectedProject && articlesErrorInfo ? (
            <EmptyState
              icon={AlertCircle}
              title={articlesErrorInfo.title}
              description={articlesErrorInfo.description}
            >
              <Button variant="outline" onClick={() => void articlesQ.refetch()}>
                تلاش مجدد
              </Button>
            </EmptyState>
          ) : selectedProject && approvedArticles.length === 0 ? (
            <EmptyState
              icon={SearchCheck}
              title="این پروژه هنوز مقاله تأییدشده ندارد"
              description="برای شروع غنی‌سازی سئو، ابتدا یک نسخه مقاله را در بخش تولید محتوا تأیید کنید."
            >
              <Button asChild variant="outline">
                <a href={`/production?projectId=${encodeURIComponent(selectedProject.id)}`}>
                  رفتن به تولید محتوا
                </a>
              </Button>
            </EmptyState>
          ) : (
            selectedProject &&
            selectedArticle && (
              <SeoWorkspace
                siteDomain={activeSite.domain}
                siteId={activeSite.siteId}
                project={selectedProject}
                article={selectedArticle}
                enrichments={enrichmentsQ.data ?? []}
                isLoading={enrichmentsQ.isLoading}
                isError={enrichmentsQ.isError}
                enrichmentsError={enrichmentsQ.error}
                onRetryEnrichments={() => void enrichmentsQ.refetch()}
                trustedSources={trustedSourcesQ.data ?? []}
                canEdit={canEdit}
                onRefresh={async () => {
                  await Promise.all([
                    queryClient.invalidateQueries({ queryKey: ["icpe", "projects"] }),
                    queryClient.invalidateQueries({
                      queryKey: ["icpe", "seo-enrichments", selectedProject.id, selectedArticle.id],
                    }),
                    queryClient.invalidateQueries({
                      queryKey: ["icpe", "trusted-sources", activeSite.siteId],
                    }),
                  ]);
                }}
              />
            )
          )}
        </div>
      )}
    </>
  );
}

function SeoWorkspace({
  siteDomain,
  siteId,
  project,
  article,
  enrichments,
  isLoading,
  isError,
  enrichmentsError,
  onRetryEnrichments,
  trustedSources,
  canEdit,
  onRefresh,
}: {
  siteDomain: string;
  siteId: string;
  project: ContentProjectDto;
  article: ArticleDto;
  enrichments: ArticleSeoEnrichmentDto[];
  isLoading: boolean;
  isError: boolean;
  enrichmentsError: unknown;
  onRetryEnrichments: () => void;
  trustedSources: Awaited<ReturnType<typeof icpeClient.listTrustedSources>>;
  canEdit: boolean;
  onRefresh: () => Promise<void>;
}) {
  const [selectedSeoId, setSelectedSeoId] = useState<string | null>(enrichments[0]?.id ?? null);
  const activeSeo = enrichments.find((e) => e.id === selectedSeoId) ?? enrichments[0] ?? null;

  const [seoTitle, setSeoTitle] = useState(activeSeo?.seo_title ?? "");
  const [metaDescription, setMetaDescription] = useState(activeSeo?.meta_description ?? "");
  const [slug, setSlug] = useState(activeSeo?.slug ?? "");
  const [canonicalUrl, setCanonicalUrl] = useState(activeSeo?.canonical_url ?? "");
  const [focusKeyword, setFocusKeyword] = useState(activeSeo?.focus_keyword ?? "");
  const [secondaryText, setSecondaryText] = useState(
    (activeSeo?.secondary_keywords ?? []).join("، "),
  );
  const [robotsIndex, setRobotsIndex] = useState(activeSeo?.robots.index ?? true);
  const [robotsFollow, setRobotsFollow] = useState(activeSeo?.robots.follow ?? true);
  const [customFocusSeed, setCustomFocusSeed] = useState("");
  const [decisionNote, setDecisionNote] = useState("");
  const [liveReport, setLiveReport] = useState<SeoValidationReportDto | null>(null);
  const [showSchema, setShowSchema] = useState(false);

  const [newSourceDomain, setNewSourceDomain] = useState("");
  const [newSourceLabel, setNewSourceLabel] = useState("");

  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);

  useEffect(() => {
    setSelectedSeoId(enrichments[0]?.id ?? null);
  }, [article.id, enrichments]);

  useEffect(() => {
    setSeoTitle(activeSeo?.seo_title ?? "");
    setMetaDescription(activeSeo?.meta_description ?? "");
    setSlug(activeSeo?.slug ?? "");
    setCanonicalUrl(activeSeo?.canonical_url ?? "");
    setFocusKeyword(activeSeo?.focus_keyword ?? "");
    setSecondaryText((activeSeo?.secondary_keywords ?? []).join("، "));
    setRobotsIndex(activeSeo?.robots.index ?? true);
    setRobotsFollow(activeSeo?.robots.follow ?? true);
    setLiveReport(null);
    setActionError(null);
  }, [
    activeSeo?.id,
    activeSeo?.version,
    activeSeo?.seo_title,
    activeSeo?.meta_description,
    activeSeo?.slug,
    activeSeo?.canonical_url,
    activeSeo?.focus_keyword,
    activeSeo?.secondary_keywords,
    activeSeo?.robots.index,
    activeSeo?.robots.follow,
  ]);

  const runSeoMutation = async (
    key: string,
    fn: () => Promise<ArticleSeoEnrichmentDto>,
    successMsg: string,
  ) => {
    setBusyAction(key);
    setActionError(null);
    setActionSuccess(null);
    try {
      const updated = await fn();
      await onRefresh();
      setSelectedSeoId(updated.id);
      setActionSuccess(successMsg);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "خطا در انجام عملیات سئو");
    } finally {
      setBusyAction(null);
    }
  };

  const handleValidate = async () => {
    if (!activeSeo) return;
    setBusyAction("validate");
    setActionError(null);
    try {
      const report = await icpeClient.validateSeoEnrichment(project.id, article.id, activeSeo.id);
      setLiveReport(report);
      setActionSuccess(`اعتبارسنجی انجام شد: امتیاز ${faNumber(report.score)} از ۱۰۰`);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "خطا در اعتبارسنجی سئو");
    } finally {
      setBusyAction(null);
    }
  };

  const handleAddSource = async () => {
    if (!newSourceDomain.trim() || !newSourceLabel.trim()) return;
    setBusyAction("add_source");
    setActionError(null);
    setActionSuccess(null);
    try {
      await icpeClient.createTrustedSource(siteId, {
        domain: newSourceDomain.trim(),
        label: newSourceLabel.trim(),
      });
      setNewSourceDomain("");
      setNewSourceLabel("");
      await onRefresh();
      setActionSuccess("منبع معتبر خارجی افزوده شد.");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "خطا در افزودن منبع معتبر");
    } finally {
      setBusyAction(null);
    }
  };

  const handleDeleteSource = async (sourceId: string) => {
    setBusyAction(`del_src_${sourceId}`);
    setActionError(null);
    setActionSuccess(null);
    try {
      await icpeClient.deleteTrustedSource(siteId, sourceId);
      await onRefresh();
      setActionSuccess("منبع معتبر حذف شد.");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "خطا در حذف منبع معتبر");
    } finally {
      setBusyAction(null);
    }
  };

  const parsedSecondary = secondaryText
    .split(/[،,]/)
    .map((s) => s.trim())
    .filter(Boolean);
  const persistedSecondary = (activeSeo?.secondary_keywords ?? [])
    .map((s) => s.trim())
    .filter(Boolean);
  const isDirty = Boolean(
    activeSeo &&
    (seoTitle.trim() !== activeSeo.seo_title.trim() ||
      metaDescription.trim() !== activeSeo.meta_description.trim() ||
      slug.trim() !== activeSeo.slug.trim() ||
      (canonicalUrl.trim() || "") !== (activeSeo.canonical_url ?? "").trim() ||
      focusKeyword.trim() !== activeSeo.focus_keyword.trim() ||
      robotsIndex !== activeSeo.robots.index ||
      robotsFollow !== activeSeo.robots.follow ||
      parsedSecondary.length !== persistedSecondary.length ||
      parsedSecondary.some((kw, idx) => kw !== persistedSecondary[idx])),
  );

  const displayedScore = liveReport?.score ?? activeSeo?.seo_score ?? 0;
  const displayedPassed = liveReport?.passed ?? activeSeo?.validation_passed ?? false;
  const displayedChecks = liveReport?.checks ?? activeSeo?.validation_results ?? [];

  return (
    <div className="space-y-4">
      <SectionCard
        title={`${article.title} (نسخه مقاله ${faNumber(article.version)})`}
        description={`پروژه: ${project.title} • ${faNumber(enrichments.length)} نسخه غنی‌سازی سئو`}
        actions={
          canEdit && (
            <div className="flex flex-wrap items-center gap-2">
              <Input
                value={customFocusSeed}
                onChange={(e) => setCustomFocusSeed(e.target.value)}
                placeholder="کلیدواژه کانونی پیشنهادی (اختیاری)"
                className="w-56"
                aria-label="کلیدواژه کانونی پیشنهادی"
              />
              <Button
                onClick={() =>
                  runSeoMutation(
                    "generate",
                    () =>
                      icpeClient.generateSeoEnrichment(project.id, article.id, {
                        include_ai_links: true,
                        custom_focus_keyword: customFocusSeed.trim() || null,
                      }),
                    "نسخه جدید سئو با موفقیت تولید شد.",
                  )
                }
                disabled={busyAction !== null}
              >
                {busyAction === "generate" ? (
                  <Loader2 className="me-2 h-4 w-4 animate-spin" />
                ) : (
                  <Sparkles className="me-2 h-4 w-4" />
                )}
                تولید سئو با هوش مصنوعی
              </Button>
            </div>
          )
        }
      >
        {actionError && (
          <div
            role="alert"
            className="mb-3 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive"
          >
            {actionError}
          </div>
        )}
        {actionSuccess && (
          <div
            role="status"
            className="mb-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-700 dark:text-emerald-300"
          >
            {actionSuccess}
          </div>
        )}

        {isLoading ? (
          <div className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            در حال بارگذاری نسخه‌های سئو…
          </div>
        ) : isError ? (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-destructive/30 bg-destructive/10 p-4 text-sm text-destructive">
            <div>
              <p className="font-medium">
                {classifyQueryError(enrichmentsError, "نسخه سئو").title}
              </p>
              <p className="text-xs">
                {classifyQueryError(enrichmentsError, "نسخه سئو").description}
              </p>
            </div>
            <Button size="sm" variant="outline" onClick={onRetryEnrichments}>
              تلاش مجدد
            </Button>
          </div>
        ) : !activeSeo ? (
          <div className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">
            هنوز نسخه غنی‌سازی سئو برای این مقاله تولید نشده است.{" "}
            {canEdit
              ? "برای شروع روی «تولید سئو با هوش مصنوعی» کلیک کنید."
              : "در انتظار ایجاد نسخه سئو توسط ویراستار."}
          </div>
        ) : (
          <div className="grid gap-5 lg:grid-cols-3">
            {/* Main Column */}
            <div className="space-y-5 lg:col-span-2">
              {/* SERP Preview */}
              <div className="rounded-xl border bg-muted/20 p-4">
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-medium text-muted-foreground">
                    پیش‌نمایش نتیجه گوگل (SERP)
                  </span>
                  <div className="flex items-center gap-2">
                    <StatusBadge tone={SEO_STATUS_META[activeSeo.status].tone}>
                      نسخه {faNumber(activeSeo.version)} • {SEO_STATUS_META[activeSeo.status].label}
                    </StatusBadge>
                    {activeSeo.ready_for_handoff && (
                      <StatusBadge tone="success">آماده تحویل انتشار</StatusBadge>
                    )}
                  </div>
                </div>
                <p className="text-base font-semibold text-blue-700 dark:text-blue-400">
                  {seoTitle || "عنوان سئو"}
                </p>
                <p
                  dir="ltr"
                  className="truncate text-start text-xs text-emerald-700 dark:text-emerald-400"
                >
                  https://{siteDomain}/{slug || "slug"}
                </p>
                <p className="mt-1 text-sm text-muted-foreground">
                  {metaDescription || "توضیحات متا در اینجا نمایش داده می‌شود."}
                </p>
              </div>

              {/* Metadata & Keywords Editor */}
              <div className="space-y-4 rounded-xl border p-4">
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-1.5 sm:col-span-2">
                    <div className="flex items-center justify-between">
                      <Label htmlFor="seo-title-input">عنوان سئو (SEO Title)</Label>
                      <span className="text-xs text-muted-foreground">
                        {faNumber(seoTitle.trim().length)} / ۶۵ کاراکتر
                      </span>
                    </div>
                    <Input
                      id="seo-title-input"
                      value={seoTitle}
                      onChange={(e) => setSeoTitle(e.target.value)}
                      disabled={!canEdit}
                    />
                  </div>

                  <div className="space-y-1.5 sm:col-span-2">
                    <div className="flex items-center justify-between">
                      <Label htmlFor="seo-meta-desc-input">توضیحات متا (Meta Description)</Label>
                      <span className="text-xs text-muted-foreground">
                        {faNumber(metaDescription.trim().length)} / ۱۶۰ کاراکتر
                      </span>
                    </div>
                    <Textarea
                      id="seo-meta-desc-input"
                      rows={3}
                      value={metaDescription}
                      onChange={(e) => setMetaDescription(e.target.value)}
                      disabled={!canEdit}
                    />
                  </div>

                  <div className="space-y-1.5">
                    <Label htmlFor="seo-slug-input">نامک (Slug)</Label>
                    <Input
                      id="seo-slug-input"
                      value={slug}
                      onChange={(e) => setSlug(e.target.value)}
                      disabled={!canEdit}
                    />
                  </div>

                  <div className="space-y-1.5">
                    <Label htmlFor="seo-canonical-input">آدرس کانونیکال (اختیاری)</Label>
                    <Input
                      id="seo-canonical-input"
                      dir="ltr"
                      className="text-start"
                      value={canonicalUrl}
                      onChange={(e) => setCanonicalUrl(e.target.value)}
                      placeholder={`https://${siteDomain}/${slug || "slug"}`}
                      disabled={!canEdit}
                    />
                  </div>

                  <div className="space-y-1.5">
                    <Label htmlFor="seo-focus-kw-input">کلیدواژه کانونی</Label>
                    <Input
                      id="seo-focus-kw-input"
                      value={focusKeyword}
                      onChange={(e) => setFocusKeyword(e.target.value)}
                      disabled={!canEdit}
                    />
                  </div>

                  <div className="space-y-1.5">
                    <Label htmlFor="seo-secondary-kws-input">
                      کلیدواژه‌های فرعی (با ویرگول جدا کنید)
                    </Label>
                    <Input
                      id="seo-secondary-kws-input"
                      value={secondaryText}
                      onChange={(e) => setSecondaryText(e.target.value)}
                      disabled={!canEdit}
                    />
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                  <div className="flex items-center gap-4 text-sm">
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={robotsIndex}
                        onChange={(e) => setRobotsIndex(e.target.checked)}
                        disabled={!canEdit}
                      />
                      Index
                    </label>
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={robotsFollow}
                        onChange={(e) => setRobotsFollow(e.target.checked)}
                        disabled={!canEdit}
                      />
                      Follow
                    </label>
                  </div>

                  {canEdit && (
                    <Button
                      variant="secondary"
                      onClick={() =>
                        runSeoMutation(
                          "save",
                          () =>
                            icpeClient.updateSeoEnrichment(project.id, article.id, activeSeo.id, {
                              seo_title: seoTitle,
                              meta_description: metaDescription,
                              slug,
                              canonical_url: canonicalUrl.trim() || null,
                              robots: { index: robotsIndex, follow: robotsFollow },
                              focus_keyword: focusKeyword,
                              secondary_keywords: secondaryText
                                .split(/[،,]/)
                                .map((s) => s.trim())
                                .filter(Boolean),
                            }),
                          "تغییرات در نسخه جدید سئو ذخیره شد.",
                        )
                      }
                      disabled={busyAction !== null}
                    >
                      {busyAction === "save" && <Loader2 className="me-2 h-4 w-4 animate-spin" />}
                      ذخیره به عنوان نسخه جدید
                    </Button>
                  )}
                </div>
              </div>

              {/* Internal Links Panel */}
              <div className="space-y-3 rounded-xl border p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Link2 className="h-4 w-4 text-primary" />
                    <h3 className="text-sm font-semibold">
                      لینک‌های داخلی ({faNumber(activeSeo.internal_links.length)})
                    </h3>
                  </div>
                  {canEdit && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        runSeoMutation(
                          "suggest_internal",
                          () =>
                            icpeClient.suggestInternalLinks(project.id, article.id, activeSeo.id),
                          "پیشنهادهای لینک داخلی دریافت شد.",
                        )
                      }
                      disabled={busyAction !== null}
                    >
                      {busyAction === "suggest_internal" ? (
                        <Loader2 className="me-1 h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Sparkles className="me-1 h-3.5 w-3.5" />
                      )}
                      پیشنهاد لینک داخلی
                    </Button>
                  )}
                </div>

                {activeSeo.internal_links.length === 0 ? (
                  <p className="text-xs text-muted-foreground">
                    هنوز لینک داخلی برای این مقاله ثبت نشده است.
                  </p>
                ) : (
                  <div className="space-y-2">
                    {activeSeo.internal_links.map((lnk) => (
                      <div
                        key={lnk.target_url}
                        className="flex flex-col gap-2 rounded-lg border bg-muted/20 p-3 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-medium">{lnk.anchor_text}</span>
                            <StatusBadge tone={LINK_APPROVAL_META[lnk.approval_status].tone}>
                              {LINK_APPROVAL_META[lnk.approval_status].label}
                            </StatusBadge>
                            <StatusBadge tone="neutral">
                              {LINK_ORIGIN_LABELS[lnk.origin]}
                            </StatusBadge>
                          </div>
                          <p className="truncate text-xs text-muted-foreground">
                            {lnk.target_title} — <span dir="ltr">{lnk.target_url}</span>
                          </p>
                        </div>

                        {canEdit && (
                          <div className="flex items-center gap-1.5">
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={busyAction !== null || lnk.approval_status === "approved"}
                              onClick={() =>
                                runSeoMutation(
                                  `int_app_${lnk.target_url}`,
                                  () =>
                                    icpeClient.decideSeoLinks(
                                      project.id,
                                      article.id,
                                      activeSeo.id,
                                      [
                                        {
                                          link_type: "internal",
                                          target_url: lnk.target_url,
                                          decision: "approved",
                                        },
                                      ],
                                    ),
                                  "لینک داخلی تأیید شد.",
                                )
                              }
                            >
                              <CheckCircle2 className="me-1 h-3.5 w-3.5 text-emerald-600" />
                              تأیید
                            </Button>
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={busyAction !== null || lnk.approval_status === "rejected"}
                              onClick={() =>
                                runSeoMutation(
                                  `int_rej_${lnk.target_url}`,
                                  () =>
                                    icpeClient.decideSeoLinks(
                                      project.id,
                                      article.id,
                                      activeSeo.id,
                                      [
                                        {
                                          link_type: "internal",
                                          target_url: lnk.target_url,
                                          decision: "rejected",
                                        },
                                      ],
                                    ),
                                  "لینک داخلی رد شد.",
                                )
                              }
                            >
                              <XCircle className="me-1 h-3.5 w-3.5 text-destructive" />
                              رد
                            </Button>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* External Links Panel */}
              <div className="space-y-3 rounded-xl border p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <ExternalLink className="h-4 w-4 text-primary" />
                    <h3 className="text-sm font-semibold">
                      منابع و لینک‌های خارجی ({faNumber(activeSeo.external_links.length)})
                    </h3>
                  </div>
                  {canEdit && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        runSeoMutation(
                          "suggest_external",
                          () =>
                            icpeClient.suggestExternalLinks(project.id, article.id, activeSeo.id),
                          "پیشنهادهای منبع خارجی معتبر دریافت شد.",
                        )
                      }
                      disabled={busyAction !== null}
                    >
                      {busyAction === "suggest_external" ? (
                        <Loader2 className="me-1 h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Sparkles className="me-1 h-3.5 w-3.5" />
                      )}
                      پیشنهاد منبع خارجی
                    </Button>
                  )}
                </div>

                {activeSeo.external_links.length === 0 ? (
                  <p className="text-xs text-muted-foreground">
                    هنوز لینک خارجی برای این مقاله ثبت نشده است.
                  </p>
                ) : (
                  <div className="space-y-2">
                    {activeSeo.external_links.map((ext) => (
                      <div
                        key={ext.url}
                        className="flex flex-col gap-2 rounded-lg border bg-muted/20 p-3 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-medium">{ext.anchor_text}</span>
                            <StatusBadge tone={LINK_APPROVAL_META[ext.approval_status].tone}>
                              {LINK_APPROVAL_META[ext.approval_status].label}
                            </StatusBadge>
                            <StatusBadge tone={ext.is_trusted_source ? "success" : "warning"}>
                              {ext.is_trusted_source ? "دامنه معتبر" : "خارج از فهرست معتبر"}
                            </StatusBadge>
                          </div>
                          <p
                            dir="ltr"
                            className="truncate text-start text-xs text-muted-foreground"
                          >
                            {ext.domain} — {ext.url}
                          </p>
                        </div>

                        {canEdit && (
                          <div className="flex items-center gap-1.5">
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={busyAction !== null || ext.approval_status === "approved"}
                              onClick={() =>
                                runSeoMutation(
                                  `ext_app_${ext.url}`,
                                  () =>
                                    icpeClient.decideSeoLinks(
                                      project.id,
                                      article.id,
                                      activeSeo.id,
                                      [
                                        {
                                          link_type: "external",
                                          target_url: ext.url,
                                          decision: "approved",
                                        },
                                      ],
                                    ),
                                  "منبع خارجی تأیید شد.",
                                )
                              }
                            >
                              <CheckCircle2 className="me-1 h-3.5 w-3.5 text-emerald-600" />
                              تأیید
                            </Button>
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={busyAction !== null || ext.approval_status === "rejected"}
                              onClick={() =>
                                runSeoMutation(
                                  `ext_rej_${ext.url}`,
                                  () =>
                                    icpeClient.decideSeoLinks(
                                      project.id,
                                      article.id,
                                      activeSeo.id,
                                      [
                                        {
                                          link_type: "external",
                                          target_url: ext.url,
                                          decision: "rejected",
                                        },
                                      ],
                                    ),
                                  "منبع خارجی رد شد.",
                                )
                              }
                            >
                              <XCircle className="me-1 h-3.5 w-3.5 text-destructive" />
                              رد
                            </Button>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Trusted External Sources Registry */}
              <div className="space-y-3 rounded-xl border p-4">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="h-4 w-4 text-primary" />
                  <h3 className="text-sm font-semibold">
                    فهرست دامنه‌های خارجی معتبر ({faNumber(trustedSources.length)})
                  </h3>
                </div>
                {canEdit && (
                  <div className="flex flex-wrap items-center gap-2">
                    <Input
                      dir="ltr"
                      className="w-48 text-start"
                      value={newSourceDomain}
                      onChange={(e) => setNewSourceDomain(e.target.value)}
                      placeholder="who.int"
                      aria-label="دامنه معتبر جدید"
                    />
                    <Input
                      className="w-48"
                      value={newSourceLabel}
                      onChange={(e) => setNewSourceLabel(e.target.value)}
                      placeholder="نام منبع"
                      aria-label="نام منبع معتبر"
                    />
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={handleAddSource}
                      disabled={
                        busyAction !== null || !newSourceDomain.trim() || !newSourceLabel.trim()
                      }
                    >
                      <Plus className="me-1 h-3.5 w-3.5" />
                      افزودن منبع
                    </Button>
                  </div>
                )}
                {trustedSources.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {trustedSources.map((src) => (
                      <div
                        key={src.id}
                        className="flex items-center gap-2 rounded-md border bg-muted/30 px-2.5 py-1 text-xs"
                      >
                        <span className="font-medium">{src.label}</span>
                        <span dir="ltr" className="text-muted-foreground">
                          ({src.domain})
                        </span>
                        {canEdit && src.site_id !== null && (
                          <button
                            type="button"
                            onClick={() => handleDeleteSource(src.id)}
                            disabled={busyAction !== null}
                            className="text-muted-foreground hover:text-destructive"
                            aria-label={`حذف ${src.domain}`}
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* JSON-LD & Rank Math Inspector */}
              <div className="rounded-xl border p-4">
                <div className="flex items-center justify-between">
                  <h3 className="text-sm font-semibold">
                    داده‌های ساختاریافته (JSON-LD) و Rank Math
                  </h3>
                  <Button size="sm" variant="ghost" onClick={() => setShowSchema((prev) => !prev)}>
                    {showSchema ? "بستن پیش‌نمایش" : "نمایش JSON-LD"}
                  </Button>
                </div>
                {showSchema && (
                  <pre
                    dir="ltr"
                    className="mt-3 max-h-64 overflow-auto rounded-lg bg-muted p-3 text-start text-xs"
                  >
                    {JSON.stringify(
                      {
                        structured_data: activeSeo.structured_data,
                        rank_math_payload: activeSeo.rank_math_payload,
                      },
                      null,
                      2,
                    )}
                  </pre>
                )}
              </div>
            </div>

            {/* Sidebar Column */}
            <div className="space-y-4">
              {/* SEO Validation & Score */}
              <div className="space-y-3 rounded-xl border p-4">
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-xs text-muted-foreground">امتیاز سئو</p>
                    <p className="text-2xl font-bold">{faNumber(displayedScore)} / ۱۰۰</p>
                  </div>
                  <StatusBadge tone={displayedPassed ? "success" : "danger"}>
                    {displayedPassed ? "واجد شرایط تأیید" : "نیازمند اصلاح"}
                  </StatusBadge>
                </div>

                <Button
                  size="sm"
                  variant="outline"
                  className="w-full"
                  onClick={handleValidate}
                  disabled={busyAction !== null}
                >
                  {busyAction === "validate" ? (
                    <Loader2 className="me-2 h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <SearchCheck className="me-2 h-3.5 w-3.5" />
                  )}
                  اعتبارسنجی مجدد
                </Button>

                <div className="space-y-2 pt-1">
                  {displayedChecks.map((chk) => (
                    <div key={chk.code} className="rounded-lg border bg-muted/20 p-2.5 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <span className="flex items-center gap-1.5 font-medium">
                          {chk.status === "pass" ? (
                            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                          ) : chk.status === "warn" ? (
                            <AlertCircle className="h-3.5 w-3.5 text-amber-500" />
                          ) : (
                            <XCircle className="h-3.5 w-3.5 text-destructive" />
                          )}
                          {chk.label}
                        </span>
                        <span className="text-muted-foreground">
                          {faNumber(chk.score_awarded)}/{faNumber(chk.max_score)}
                        </span>
                      </div>
                      <p className="mt-1 text-muted-foreground">{chk.message}</p>
                    </div>
                  ))}
                </div>
              </div>

              {/* HITL Review & Approval */}
              <div className="space-y-3 rounded-xl border p-4">
                <h3 className="text-sm font-semibold">تأیید انسانی و آماده‌سازی انتشار</h3>
                {canEdit && (activeSeo.status === "draft" || activeSeo.status === "rejected") && (
                  <div className="space-y-2">
                    {isDirty && (
                      <p role="alert" className="text-xs text-amber-600 dark:text-amber-400">
                        تغییرات ذخیره‌نشده وجود دارد. ابتدا تغییرات را به عنوان نسخه جدید ذخیره
                        کنید.
                      </p>
                    )}
                    <Button
                      className="w-full"
                      disabled={busyAction !== null || !activeSeo.validation_passed || isDirty}
                      onClick={() =>
                        runSeoMutation(
                          "submit",
                          () =>
                            icpeClient.submitSeoEnrichment(project.id, article.id, activeSeo.id),
                          "نسخه سئو برای تأیید ارسال شد.",
                        )
                      }
                    >
                      {busyAction === "submit" ? (
                        <Loader2 className="me-2 h-4 w-4 animate-spin" />
                      ) : (
                        <Send className="me-2 h-4 w-4" />
                      )}
                      ارسال برای تأیید
                    </Button>
                  </div>
                )}

                {canEdit && activeSeo.status === "pending_approval" && (
                  <div className="space-y-2">
                    <Textarea
                      rows={2}
                      value={decisionNote}
                      onChange={(e) => setDecisionNote(e.target.value)}
                      placeholder="یادداشت بررسی (اختیاری)…"
                      aria-label="یادداشت بررسی سئو"
                    />
                    <div className="grid grid-cols-2 gap-2">
                      <Button
                        disabled={busyAction !== null}
                        onClick={() =>
                          runSeoMutation(
                            "approve",
                            () =>
                              icpeClient.decideSeoEnrichment(
                                project.id,
                                article.id,
                                activeSeo.id,
                                "approved",
                                decisionNote.trim() || undefined,
                              ),
                            "نسخه سئو تأیید و آماده تحویل شد.",
                          )
                        }
                      >
                        <CheckCircle2 className="me-1 h-4 w-4" />
                        تأیید نهایی
                      </Button>
                      <Button
                        variant="destructive"
                        disabled={busyAction !== null}
                        onClick={() =>
                          runSeoMutation(
                            "reject",
                            () =>
                              icpeClient.decideSeoEnrichment(
                                project.id,
                                article.id,
                                activeSeo.id,
                                "rejected",
                                decisionNote.trim() || undefined,
                              ),
                            "نسخه سئو رد شد.",
                          )
                        }
                      >
                        <XCircle className="me-1 h-4 w-4" />
                        رد نسخه
                      </Button>
                    </div>
                  </div>
                )}

                <div className="space-y-1 text-xs text-muted-foreground">
                  {activeSeo.ai_provider_name && (
                    <p>
                      مدل: {activeSeo.ai_provider_name} / {activeSeo.ai_model_key}
                    </p>
                  )}
                  {activeSeo.cost_basis !== "unknown" && (
                    <p>
                      هزینه ({activeSeo.cost_basis}): \$
                      {(activeSeo.measured_cost_usd ?? activeSeo.estimated_cost_usd ?? 0).toFixed(
                        4,
                      )}
                    </p>
                  )}
                  {activeSeo.reviewed_by && (
                    <p>
                      بررسی توسط: {activeSeo.reviewed_by}{" "}
                      {activeSeo.decision_note ? `— ${activeSeo.decision_note}` : ""}
                    </p>
                  )}
                </div>
              </div>

              {/* Revision History */}
              <div className="space-y-2 rounded-xl border p-4">
                <h3 className="text-sm font-semibold">تاریخچه نسخه‌های سئو</h3>
                <div className="space-y-1.5">
                  {enrichments.map((rev) => {
                    const isActive = rev.id === activeSeo.id;
                    return (
                      <button
                        key={rev.id}
                        type="button"
                        onClick={() => setSelectedSeoId(rev.id)}
                        className={`flex w-full items-center justify-between rounded-lg border px-3 py-2 text-start text-xs transition-colors ${
                          isActive ? "border-primary bg-primary/5" : "hover:bg-muted/40"
                        }`}
                      >
                        <div>
                          <p className="font-medium">
                            نسخه {faNumber(rev.version)} • امتیاز {faNumber(rev.seo_score)}
                          </p>
                          <p className="text-muted-foreground">{faDate(rev.created_at)}</p>
                        </div>
                        <div className="flex flex-col items-end gap-1">
                          <StatusBadge tone={SEO_STATUS_META[rev.status].tone}>
                            {SEO_STATUS_META[rev.status].label}
                          </StatusBadge>
                          {rev.ready_for_handoff && (
                            <span className="text-[11px] font-medium text-emerald-600">
                              آماده تحویل
                            </span>
                          )}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          </div>
        )}
      </SectionCard>

      {project && <WordPressPublishPanel projectId={project.id} siteId={project.site_id} />}

      {project && (
        <WordPressPublishPanel projectId={project.id} siteId={project.site_id} />
      )}
    </div>
  );
}
