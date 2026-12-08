import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Image as ImageIcon,
  Loader2,
  PenLine,
  Plus,
  Send,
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
import { SiteHydrationGate, useSites } from "@/features/keywords/SiteContext";
import { SiteSelector } from "@/features/keywords/SiteSelector";
import { MediaPickerDialog } from "@/features/media/MediaPickerDialog";
import {
  icpeClient,
  type ArticleDto,
  type ArticleStatus,
  type ContentProjectDto,
  type GutenbergBlockDto,
} from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";

const ARTICLE_STATUS_META: Record<ArticleStatus, { label: string; tone: StatusTone }> = {
  draft: { label: "پیش‌نویس", tone: "neutral" },
  pending_approval: { label: "در انتظار تأیید", tone: "warning" },
  approved: { label: "تأیید شده", tone: "success" },
  rejected: { label: "رد شده", tone: "danger" },
};

const BLOCK_TYPE_LABELS: Record<GutenbergBlockDto["type"], string> = {
  "core/heading": "تیتر",
  "core/paragraph": "پاراگراف",
  "core/list": "فهرست",
  "core/quote": "نقل‌قول",
  "core/code": "کد",
  "core/separator": "جداکننده",
  "core/image": "تصویر",
};

export function ProductionPage({ initialProjectId }: { initialProjectId?: string | undefined }) {
  return (
    <SiteHydrationGate>
      <ProductionContent initialProjectId={initialProjectId} />
    </SiteHydrationGate>
  );
}

function ProductionContent({ initialProjectId }: { initialProjectId?: string | undefined }) {
  const { mode, activeSite, activeSiteId } = useSites();
  const isLive = mode === "live";
  const queryClient = useQueryClient();

  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(
    initialProjectId ?? null,
  );

  const projectsQ = useQuery({
    queryKey: ["icpe", "projects", activeSiteId],
    queryFn: () => icpeClient.listProjects({ siteId: activeSiteId ?? undefined }),
    enabled: isLive && Boolean(activeSiteId),
  });

  useEffect(() => {
    if (initialProjectId) {
      setSelectedProjectId(initialProjectId);
      return;
    }
    const list = projectsQ.data ?? [];
    const preferred = list.find((p) => p.approved_brief_id) ?? list[0] ?? null;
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
    enabled: isLive && Boolean(selectedProjectId),
  });

  return (
    <>
      <PageHeader
        title="تولید محتوا"
        description="تولید مقاله ساختاریافته از بریف تأییدشده، ویرایش بلوک‌ها، نسخه‌بندی تغییرناپذیر و تأیید انسانی."
        meta={
          isLive ? (
            <StatusBadge tone="success">متصل به FastAPI</StatusBadge>
          ) : (
            <StatusBadge tone="warning">بک‌اند در دسترس نیست</StatusBadge>
          )
        }
      />

      <div className="mb-6 flex flex-col gap-3 rounded-xl border bg-card p-4 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-sm text-muted-foreground">
          {isLive
            ? "تولید مقاله تنها از بریف تأییدشده پروژه انجام می‌شود و هر ویرایش یک نسخه جدید می‌سازد."
            : "برای تولید و ویرایش مقاله، اتصال زنده به بک‌اند FastAPI لازم است."}
        </p>
        <SiteSelector />
      </div>

      {!isLive ? (
        <EmptyState
          icon={PenLine}
          title="اتصال زنده به بک‌اند برقرار نیست"
          description="تولید مقاله هوش مصنوعی و مدیریت نسخه‌های مقاله تنها در حالت اتصال زنده به FastAPI فعال است."
        />
      ) : !activeSite ? (
        <EmptyState
          icon={PenLine}
          title="هیچ سایت فعالی انتخاب نشده است"
          description="ابتدا یک سایت فعال انتخاب کنید."
        />
      ) : projectsQ.isLoading ? (
        <EmptyState
          icon={Loader2}
          title="در حال بارگذاری پروژه‌ها…"
          description="در حال دریافت فهرست پروژه‌های محتوا."
        />
      ) : (projectsQ.data ?? []).length === 0 ? (
        <EmptyState
          icon={PenLine}
          title="پروژه محتوایی برای این سایت یافت نشد"
          description="ابتدا در بخش پروژه‌های محتوا یک پروژه بسازید و بریف آن را تأیید کنید."
        />
      ) : (
        <div className="space-y-5">
          <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-card p-4">
            <Label htmlFor="cp02-project-select" className="text-sm font-medium">
              پروژه فعال:
            </Label>
            <Select
              dir="rtl"
              value={selectedProjectId ?? ""}
              onValueChange={(val) => setSelectedProjectId(val)}
            >
              <SelectTrigger id="cp02-project-select" className="w-full sm:w-80">
                <SelectValue placeholder="انتخاب پروژه" />
              </SelectTrigger>
              <SelectContent>
                {(projectsQ.data ?? []).map((p) => (
                  <SelectItem key={p.id} value={p.id}>
                    {p.title} {p.approved_brief_id ? "✓ بریف تأییدشده" : "(بدون بریف تأییدشده)"}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {selectedProject && (
            <ArticleWorkspace
              project={selectedProject}
              articles={articlesQ.data ?? []}
              isLoading={articlesQ.isLoading}
              isError={articlesQ.isError}
              onRefresh={async () => {
                await Promise.all([
                  queryClient.invalidateQueries({ queryKey: ["icpe", "projects"] }),
                  queryClient.invalidateQueries({
                    queryKey: ["icpe", "articles", selectedProject.id],
                  }),
                ]);
              }}
            />
          )}
        </div>
      )}
    </>
  );
}

function ArticleWorkspace({
  project,
  articles,
  isLoading,
  isError,
  onRefresh,
}: {
  project: ContentProjectDto;
  articles: ArticleDto[];
  isLoading: boolean;
  isError: boolean;
  onRefresh: () => Promise<void>;
}) {
  const [selectedArticleId, setSelectedArticleId] = useState<string | null>(
    articles[0]?.id ?? null,
  );
  const activeArticle = articles.find((a) => a.id === selectedArticleId) ?? articles[0] ?? null;

  const [title, setTitle] = useState(activeArticle?.title ?? "");
  const [excerpt, setExcerpt] = useState(activeArticle?.excerpt ?? "");
  const [blocks, setBlocks] = useState<GutenbergBlockDto[]>(activeArticle?.blocks ?? []);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [editingImageIndex, setEditingImageIndex] = useState<number | null>(null);
  const [advancedMode, setAdvancedMode] = useState(false);
  const [decisionNote, setDecisionNote] = useState("");
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);

  useEffect(() => {
    setSelectedArticleId(articles[0]?.id ?? null);
  }, [project.id, articles]);

  useEffect(() => {
    setTitle(activeArticle?.title ?? "");
    setExcerpt(activeArticle?.excerpt ?? "");
    setBlocks(activeArticle?.blocks ?? []);
    setActionError(null);
  }, [
    activeArticle?.id,
    activeArticle?.version,
    activeArticle?.title,
    activeArticle?.excerpt,
    activeArticle?.blocks,
  ]);

  const runAction = async (key: string, fn: () => Promise<ArticleDto>, successMsg: string) => {
    setBusyAction(key);
    setActionError(null);
    setActionSuccess(null);
    try {
      const updated = await fn();
      await onRefresh();
      setSelectedArticleId(updated.id);
      setActionSuccess(successMsg);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "خطا در انجام عملیات");
    } finally {
      setBusyAction(null);
    }
  };

  const approvedArticle = project.approved_article_id
    ? (articles.find((a) => a.id === project.approved_article_id) ?? null)
    : null;

  const hasApprovedBrief = Boolean(project.approved_brief_id);

  return (
    <div className="space-y-4">
      <SectionCard
        title={project.title}
        description={
          hasApprovedBrief
            ? `بریف تأییدشده آماده تولید مقاله است • ${faNumber(articles.length)} نسخه مقاله`
            : "این پروژه هنوز بریف تأییدشده ندارد. ابتدا بریف را در بخش پروژه‌ها تأیید کنید."
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge tone={hasApprovedBrief ? "success" : "warning"}>
              {hasApprovedBrief ? "بریف تأییدشده" : "بریف تأیید نشده"}
            </StatusBadge>
            <Button
              size="sm"
              disabled={!hasApprovedBrief || busyAction !== null}
              onClick={() =>
                void runAction(
                  "generate",
                  () => icpeClient.generateArticle(project.id),
                  "پیش‌نویس مقاله با موفقیت تولید شد.",
                )
              }
            >
              {busyAction === "generate" ? (
                <Loader2 className="size-4 animate-spin" />
              ) : (
                <Sparkles className="size-4" />
              )}
              {articles.length > 0 ? "تولید نسخه جدید مقاله" : "تولید مقاله با هوش مصنوعی"}
            </Button>
          </div>
        }
      >
        {!hasApprovedBrief && (
          <p className="text-xs text-muted-foreground">
            تولید مقاله تنها از روی یک بریف تأییدشده مجاز است.
          </p>
        )}
      </SectionCard>

      {actionError && (
        <div
          role="alert"
          className="rounded-lg border border-destructive/40 bg-destructive/10 px-4 py-3 text-sm text-destructive"
        >
          {actionError}
        </div>
      )}
      {actionSuccess && (
        <div
          role="status"
          className="rounded-lg border border-success/40 bg-success-soft px-4 py-3 text-sm text-foreground"
        >
          {actionSuccess}
        </div>
      )}

      {isLoading ? (
        <SectionCard title="مقاله">
          <p className="text-sm text-muted-foreground">در حال بارگذاری مقالات…</p>
        </SectionCard>
      ) : isError ? (
        <SectionCard title="مقاله">
          <p className="text-sm text-destructive">خطا در دریافت مقالات پروژه.</p>
        </SectionCard>
      ) : !activeArticle ? (
        <SectionCard title="مقاله">
          <p className="text-sm text-muted-foreground">
            هنوز مقاله‌ای برای این پروژه تولید نشده است.
          </p>
        </SectionCard>
      ) : (
        <SectionCard
          title={`مقاله (نسخه ${faNumber(activeArticle.version)})`}
          {...(approvedArticle && approvedArticle.id !== activeArticle.id
            ? {
                description: `نسخه تأییدشده فعلی برای تحویل: نسخه ${faNumber(approvedArticle.version)}`,
              }
            : {})}
          actions={
            <div className="flex flex-wrap items-center gap-2">
              {articles.length > 1 && (
                <Select
                  dir="rtl"
                  value={activeArticle.id}
                  onValueChange={(id) => setSelectedArticleId(id)}
                >
                  <SelectTrigger className="h-8 w-44 text-xs" aria-label="انتخاب نسخه مقاله">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {articles.map((a) => (
                      <SelectItem key={a.id} value={a.id}>
                        نسخه {faNumber(a.version)} ({ARTICLE_STATUS_META[a.status].label})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
              <StatusBadge tone={ARTICLE_STATUS_META[activeArticle.status].tone}>
                {ARTICLE_STATUS_META[activeArticle.status].label}
              </StatusBadge>
              {activeArticle.ready_for_handoff && activeArticle.status === "approved" && (
                <StatusBadge tone="success">آماده تحویل (Ready for Handoff)</StatusBadge>
              )}
              <Button size="sm" variant="ghost" onClick={() => setAdvancedMode((v) => !v)}>
                {advancedMode ? "نمای ساده" : "جزئیات پیشرفته و HTML گوتنبرگ"}
              </Button>
            </div>
          }
        >
          <div className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-1.5 sm:col-span-2">
                <Label htmlFor="article-title">عنوان مقاله</Label>
                <Input
                  id="article-title"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </div>
              <div className="space-y-1.5 sm:col-span-2">
                <Label htmlFor="article-excerpt">چکیده</Label>
                <Textarea
                  id="article-excerpt"
                  rows={2}
                  value={excerpt}
                  onChange={(e) => setExcerpt(e.target.value)}
                />
              </div>
            </div>

            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Label>بلوک‌های محتوا ({faNumber(activeArticle.word_count)} کلمه)</Label>
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() =>
                      setBlocks([...blocks, { type: "core/paragraph", content: "پاراگراف جدید" }])
                    }
                  >
                    <Plus className="size-3.5" />
                    افزودن پاراگراف
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setEditingImageIndex(null);
                      setPickerOpen(true);
                    }}
                  >
                    <ImageIcon className="size-3.5" />
                    افزودن تصویر
                  </Button>
                </div>
              </div>

              {blocks.map((block, idx) => (
                <div key={idx} className="space-y-2 rounded-lg border bg-muted/20 p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-medium text-muted-foreground">
                      {BLOCK_TYPE_LABELS[block.type]}
                      {block.type === "core/heading" ? ` (H${block.level})` : ""}
                    </span>
                    {blocks.length > 1 && (
                      <Button
                        type="button"
                        size="icon"
                        variant="ghost"
                        className="size-7"
                        aria-label="حذف بلوک"
                        onClick={() => setBlocks(blocks.filter((_, i) => i !== idx))}
                      >
                        <Trash2 className="size-3.5" />
                      </Button>
                    )}
                  </div>

                  {block.type === "core/list" ? (
                    <Textarea
                      rows={3}
                      value={block.items.join("\n")}
                      onChange={(e) => {
                        const items = e.target.value
                          .split("\n")
                          .map((s) => s.trim())
                          .filter(Boolean);
                        setBlocks(
                          blocks.map((b, i) =>
                            i === idx && b.type === "core/list"
                              ? { ...b, items: items.length > 0 ? items : ["مورد"] }
                              : b,
                          ),
                        );
                      }}
                    />
                  ) : block.type === "core/separator" ? (
                    <hr className="border-dashed" />
                  ) : block.type === "core/image" ? (
                    <div className="space-y-2 rounded-md border bg-background p-3 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-muted-foreground">
                          {block.media_asset_id
                            ? `تصویر کتابخانه (${block.media_asset_id})`
                            : block.src
                              ? `لینک خارجی: ${block.src}`
                              : "بدون منبع تصویر"}
                        </span>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setEditingImageIndex(idx);
                            setPickerOpen(true);
                          }}
                        >
                          تغییر تصویر
                        </Button>
                      </div>
                      <div className="grid gap-2 sm:grid-cols-2">
                        <Input
                          value={block.alt ?? ""}
                          placeholder="متن جایگزین (Alt)"
                          onChange={(e) =>
                            setBlocks(
                              blocks.map((b, i) =>
                                i === idx && b.type === "core/image"
                                  ? { ...b, alt: e.target.value }
                                  : b,
                              ),
                            )
                          }
                        />
                        <Input
                          value={block.caption ?? ""}
                          placeholder="کپشن تصویر"
                          onChange={(e) =>
                            setBlocks(
                              blocks.map((b, i) =>
                                i === idx && b.type === "core/image"
                                  ? { ...b, caption: e.target.value }
                                  : b,
                              ),
                            )
                          }
                        />
                      </div>
                    </div>
                  ) : (
                    <Textarea
                      rows={block.type === "core/heading" ? 1 : 3}
                      value={block.content}
                      onChange={(e) =>
                        setBlocks(
                          blocks.map((b, i) =>
                            i === idx && "content" in b ? { ...b, content: e.target.value } : b,
                          ),
                        )
                      }
                    />
                  )}
                </div>
              ))}
            </div>

            {advancedMode && (
              <div className="space-y-3 border-t pt-4">
                <div className="rounded-lg bg-muted/40 p-3 text-xs text-muted-foreground">
                  <p>
                    ارائه‌دهنده / مدل:{" "}
                    <strong className="text-foreground">
                      {activeArticle.ai_provider_name ?? "نامشخص"} /{" "}
                      {activeArticle.ai_model_key ?? "نامشخص"}
                    </strong>
                  </p>
                  <p className="mt-1">
                    توکن ورودی / خروجی:{" "}
                    {activeArticle.input_tokens !== null
                      ? faNumber(activeArticle.input_tokens)
                      : "نامشخص"}{" "}
                    /{" "}
                    {activeArticle.output_tokens !== null
                      ? faNumber(activeArticle.output_tokens)
                      : "نامشخص"}{" "}
                    • هزینه:{" "}
                    {activeArticle.measured_cost_usd !== null
                      ? `$${activeArticle.measured_cost_usd} (واقعی)`
                      : activeArticle.estimated_cost_usd !== null
                        ? `$${activeArticle.estimated_cost_usd} (تخمینی)`
                        : "نامشخص"}
                  </p>
                  <p className="mt-1">ایجاد نسخه: {faDate(activeArticle.created_at)}</p>
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="gutenberg-preview">
                    خروجی سریالایز‌شده گوتنبرگ (فقط خواندنی)
                  </Label>
                  <Textarea
                    id="gutenberg-preview"
                    dir="ltr"
                    readOnly
                    rows={6}
                    value={activeArticle.serialized_html}
                    className="font-mono text-xs"
                  />
                </div>
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2 border-t pt-4">
              <Button
                variant="outline"
                disabled={busyAction !== null || !title.trim() || blocks.length === 0}
                onClick={() =>
                  void runAction(
                    "save",
                    () =>
                      icpeClient.updateArticle(project.id, activeArticle.id, {
                        title: title.trim(),
                        excerpt: excerpt.trim() || null,
                        blocks,
                      }),
                    "نسخه جدید مقاله ذخیره شد.",
                  )
                }
              >
                ذخیره ویرایش‌ها
              </Button>

              {(activeArticle.status === "draft" || activeArticle.status === "rejected") && (
                <Button
                  disabled={busyAction !== null}
                  onClick={() =>
                    void runAction(
                      "submit",
                      () => icpeClient.submitArticle(project.id, activeArticle.id),
                      "مقاله برای تأیید انسانی ارسال شد.",
                    )
                  }
                >
                  <Send className="size-4" />
                  ارسال برای تأیید
                </Button>
              )}

              {activeArticle.status === "pending_approval" && (
                <div className="flex w-full flex-wrap items-center gap-2 pt-2">
                  <Input
                    value={decisionNote}
                    onChange={(e) => setDecisionNote(e.target.value)}
                    placeholder="یادداشت بررسی (اختیاری)…"
                    className="h-9 sm:max-w-xs"
                  />
                  <Button
                    disabled={busyAction !== null}
                    onClick={() =>
                      void runAction(
                        "approve",
                        () =>
                          icpeClient.decideArticle(
                            project.id,
                            activeArticle.id,
                            "approved",
                            decisionNote || undefined,
                          ),
                        "مقاله تأیید شد و آماده تحویل است.",
                      )
                    }
                  >
                    <CheckCircle2 className="size-4" />
                    تأیید مقاله
                  </Button>
                  <Button
                    variant="destructive"
                    disabled={busyAction !== null}
                    onClick={() =>
                      void runAction(
                        "reject",
                        () =>
                          icpeClient.decideArticle(
                            project.id,
                            activeArticle.id,
                            "rejected",
                            decisionNote || undefined,
                          ),
                        "مقاله رد شد.",
                      )
                    }
                  >
                    <XCircle className="size-4" />
                    رد مقاله
                  </Button>
                </div>
              )}
            </div>
          </div>
        </SectionCard>
      )}

      <MediaPickerDialog
        open={pickerOpen}
        onOpenChange={setPickerOpen}
        siteId={project.site_id}
        initialValue={
          editingImageIndex !== null && blocks[editingImageIndex]?.type === "core/image"
            ? {
                mediaAssetId: blocks[editingImageIndex].media_asset_id,
                src: blocks[editingImageIndex].src,
                alt: blocks[editingImageIndex].alt,
                caption: blocks[editingImageIndex].caption,
              }
            : undefined
        }
        onSelect={(imgBlock) => {
          if (editingImageIndex !== null) {
            setBlocks(blocks.map((b, i) => (i === editingImageIndex ? imgBlock : b)));
          } else {
            setBlocks([...blocks, imgBlock]);
          }
          setEditingImageIndex(null);
        }}
      />
    </div>
  );
}
