import { useEffect, useState } from "react";
import { Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, FolderKanban, Loader2, Plus, Send, Sparkles, XCircle } from "lucide-react";
import { EmptyState } from "@/components/common/EmptyState";
import { PageHeader } from "@/components/common/PageHeader";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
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
import {
  icpeClient,
  type BriefContentDto,
  type BriefStatus,
  type ContentBriefDto,
  type ProjectStatus,
} from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";

const PROJECT_STATUS_META: Record<ProjectStatus, { label: string; tone: StatusTone }> = {
  draft: { label: "پیش‌نویس", tone: "neutral" },
  brief_generated: { label: "بریف تولید شده", tone: "info" },
  in_review: { label: "در انتظار تأیید", tone: "warning" },
  approved: { label: "تأیید شده", tone: "success" },
  rejected: { label: "رد شده", tone: "danger" },
};

const BRIEF_STATUS_META: Record<BriefStatus, { label: string; tone: StatusTone }> = {
  draft: { label: "پیش‌نویس", tone: "neutral" },
  pending_approval: { label: "در انتظار تأیید", tone: "warning" },
  approved: { label: "تأیید شده", tone: "success" },
  rejected: { label: "رد شده", tone: "danger" },
};

export function ProjectsPage({ initialProjectId }: { initialProjectId?: string | undefined }) {
  return (
    <SiteHydrationGate>
      <ProjectsContent initialProjectId={initialProjectId} />
    </SiteHydrationGate>
  );
}

function ProjectsContent({ initialProjectId }: { initialProjectId?: string | undefined }) {
  const { mode, activeSite, activeSiteId } = useSites();
  const isLive = mode === "live";
  const queryClient = useQueryClient();

  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(
    initialProjectId ?? null,
  );
  const [createOpen, setCreateOpen] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [pickedKeywordIds, setPickedKeywordIds] = useState<Set<string>>(new Set());
  const [createError, setCreateError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  const projectsQ = useQuery({
    queryKey: ["icpe", "projects", activeSiteId],
    queryFn: () => icpeClient.listProjects({ siteId: activeSiteId ?? undefined }),
    enabled: isLive && Boolean(activeSiteId),
  });

  const detailQ = useQuery({
    queryKey: ["icpe", "project", selectedProjectId],
    queryFn: () => icpeClient.getProject(selectedProjectId!),
    enabled: isLive && Boolean(selectedProjectId),
  });

  const keywordsQ = useQuery({
    queryKey: ["icpe", "keywords", "picker", activeSiteId],
    queryFn: () => icpeClient.listKeywordsPage(activeSiteId!, { page: 1, pageSize: 100 }),
    enabled: isLive && Boolean(activeSiteId) && createOpen,
  });

  useEffect(() => {
    if (initialProjectId) {
      setSelectedProjectId(initialProjectId);
      return;
    }
    const list = projectsQ.data ?? [];
    if (list.length > 0 && (!selectedProjectId || !list.some((p) => p.id === selectedProjectId))) {
      setSelectedProjectId(list[0]!.id);
    } else if (list.length === 0) {
      setSelectedProjectId(null);
    }
  }, [initialProjectId, projectsQ.data, selectedProjectId]);

  const handleCreateProject = async () => {
    if (!activeSiteId || !newTitle.trim() || pickedKeywordIds.size === 0) return;
    setCreating(true);
    setCreateError(null);
    try {
      const ids = Array.from(pickedKeywordIds);
      const created = await icpeClient.createProject({
        site_id: activeSiteId,
        title: newTitle.trim(),
        language: "fa",
        keyword_ids: ids,
        primary_keyword_id: ids[0],
      });
      setCreateOpen(false);
      setNewTitle("");
      setPickedKeywordIds(new Set());
      await queryClient.invalidateQueries({ queryKey: ["icpe", "projects"] });
      setSelectedProjectId(created.id);
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "خطا در ایجاد پروژه محتوا");
    } finally {
      setCreating(false);
    }
  };

  return (
    <>
      <PageHeader
        title="پروژه‌های محتوا"
        description="ایجاد پروژه محتوا از کلمات کلیدی، تولید بریف هوشمند و تأیید انسانی پیش از تولید مقاله."
        meta={
          <div className="flex flex-wrap items-center gap-2">
            {isLive ? (
              <StatusBadge tone="success">متصل به FastAPI</StatusBadge>
            ) : (
              <StatusBadge tone="warning">بک‌اند در دسترس نیست</StatusBadge>
            )}
            {isLive && activeSite && (
              <Button size="sm" onClick={() => setCreateOpen(true)}>
                <Plus className="size-4" />
                پروژه جدید
              </Button>
            )}
          </div>
        }
      />

      <div className="mb-6 flex flex-col gap-3 rounded-xl border bg-card p-4 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-sm text-muted-foreground">
          {isLive
            ? "پروژه‌ها و بریف‌های محتوا به‌صورت زنده در FastAPI و PostgreSQL ذخیره می‌شوند."
            : "برای مدیریت پروژه‌های محتوا و تولید بریف هوشمند، اتصال به بک‌اند FastAPI لازم است."}
        </p>
        <SiteSelector />
      </div>

      {!isLive ? (
        <EmptyState
          icon={FolderKanban}
          title="اتصال زنده به بک‌اند برقرار نیست"
          description="تولید بریف هوش مصنوعی و ثبت پروژه‌های محتوا تنها در حالت اتصال زنده به FastAPI فعال است."
        />
      ) : !activeSite ? (
        <EmptyState
          icon={FolderKanban}
          title="هیچ سایت فعالی انتخاب نشده است"
          description="ابتدا یک سایت فعال در بخش هوشمندی کلمات کلیدی انتخاب کنید."
        />
      ) : projectsQ.isLoading ? (
        <EmptyState
          icon={Loader2}
          title="در حال بارگذاری پروژه‌ها…"
          description="در حال دریافت پروژه‌های محتوا از سرور."
        />
      ) : projectsQ.isError ? (
        <EmptyState
          icon={FolderKanban}
          title="خطا در دریافت پروژه‌ها"
          description="امکان دریافت فهرست پروژه‌های محتوا از سرور وجود نداشت."
        />
      ) : (projectsQ.data ?? []).length === 0 ? (
        <EmptyState
          icon={FolderKanban}
          title="هنوز پروژه محتوایی ثبت نشده است"
          description="از پایگاه کلمات کلیدی کلمات هدف را انتخاب کنید یا همینجا یک پروژه جدید بسازید."
        >
          <Button onClick={() => setCreateOpen(true)}>
            <Plus className="size-4" />
            ایجاد اولین پروژه
          </Button>
        </EmptyState>
      ) : (
        <div className="grid gap-5 lg:grid-cols-12">
          <div className="space-y-3 lg:col-span-4">
            {(projectsQ.data ?? []).map((proj) => {
              const meta = PROJECT_STATUS_META[proj.status];
              const isSelected = proj.id === selectedProjectId;
              return (
                <button
                  key={proj.id}
                  type="button"
                  onClick={() => setSelectedProjectId(proj.id)}
                  className={`w-full rounded-xl border p-4 text-start transition-colors ${
                    isSelected
                      ? "border-primary bg-primary-soft/40"
                      : "bg-card hover:border-primary/40"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <h3 className="font-medium leading-6">{proj.title}</h3>
                    <StatusBadge tone={meta.tone}>{meta.label}</StatusBadge>
                  </div>
                  <p className="mt-2 text-xs text-muted-foreground">
                    {faNumber(proj.keywords.length)} کلمه کلیدی • {faDate(proj.created_at)}
                  </p>
                </button>
              );
            })}
          </div>

          <div className="lg:col-span-8">
            {detailQ.isLoading ? (
              <SectionCard title="جزئیات پروژه">
                <p className="text-sm text-muted-foreground">در حال بارگذاری جزئیات پروژه…</p>
              </SectionCard>
            ) : detailQ.isError || !detailQ.data ? (
              <SectionCard title="جزئیات پروژه">
                <p className="text-sm text-destructive">خطا در دریافت جزئیات پروژه.</p>
              </SectionCard>
            ) : (
              <ProjectDetailPanel
                project={detailQ.data}
                onRefresh={async () => {
                  await Promise.all([
                    queryClient.invalidateQueries({ queryKey: ["icpe", "projects"] }),
                    queryClient.invalidateQueries({
                      queryKey: ["icpe", "project", detailQ.data.id],
                    }),
                  ]);
                }}
              />
            )}
          </div>
        </div>
      )}

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent dir="rtl" className="max-w-lg">
          <DialogHeader className="text-start">
            <DialogTitle>ایجاد پروژه محتوای جدید</DialogTitle>
            <DialogDescription>
              عنوان پروژه و کلمات کلیدی هدف را از سایت فعال انتخاب کنید.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-2">
            <div className="space-y-1.5">
              <Label htmlFor="new-proj-title">عنوان پروژه</Label>
              <Input
                id="new-proj-title"
                value={newTitle}
                onChange={(e) => setNewTitle(e.target.value)}
                placeholder="مثلاً: راهنمای خرید کوله پشتی کوهنوردی"
              />
            </div>
            <div className="space-y-2">
              <Label>انتخاب کلمات کلیدی (حداقل یک مورد)</Label>
              <div className="max-h-52 space-y-1.5 overflow-y-auto rounded-lg border p-2.5">
                {keywordsQ.isLoading ? (
                  <p className="text-xs text-muted-foreground">در حال دریافت کلمات کلیدی…</p>
                ) : (keywordsQ.data?.items ?? []).length === 0 ? (
                  <p className="text-xs text-muted-foreground">
                    کلمه کلیدی فعالی برای این سایت ثبت نشده است.
                  </p>
                ) : (
                  (keywordsQ.data?.items ?? []).map((kw) => {
                    const checked = pickedKeywordIds.has(kw.id);
                    return (
                      <label
                        key={kw.id}
                        className="flex cursor-pointer items-center gap-2.5 rounded px-2 py-1 text-sm hover:bg-muted/50"
                      >
                        <Checkbox
                          checked={checked}
                          onCheckedChange={() =>
                            setPickedKeywordIds((prev) => {
                              const next = new Set(prev);
                              if (next.has(kw.id)) next.delete(kw.id);
                              else next.add(kw.id);
                              return next;
                            })
                          }
                        />
                        <span>{kw.keyword}</span>
                      </label>
                    );
                  })
                )}
              </div>
            </div>
            {createError && (
              <p role="alert" className="text-xs text-destructive">
                {createError}
              </p>
            )}
          </div>
          <DialogFooter className="gap-2">
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              انصراف
            </Button>
            <Button
              disabled={creating || !newTitle.trim() || pickedKeywordIds.size === 0}
              onClick={() => void handleCreateProject()}
            >
              {creating ? "در حال ایجاد…" : "ایجاد پروژه"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function ProjectDetailPanel({
  project,
  onRefresh,
}: {
  project: Awaited<ReturnType<typeof icpeClient.getProject>>;
  onRefresh: () => Promise<void>;
}) {
  const [selectedBriefId, setSelectedBriefId] = useState<string | null>(
    project.latest_brief?.id ?? project.briefs[0]?.id ?? null,
  );
  const activeBrief: ContentBriefDto | null =
    project.briefs.find((b) => b.id === selectedBriefId) ??
    project.latest_brief ??
    project.briefs[0] ??
    null;
  const approvedBrief = project.approved_brief_id
    ? (project.briefs.find((b) => b.id === project.approved_brief_id) ?? null)
    : null;
  const [draft, setDraft] = useState<BriefContentDto | null>(activeBrief?.brief ?? null);
  const [advancedMode, setAdvancedMode] = useState(false);
  const [decisionNote, setDecisionNote] = useState("");
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);

  useEffect(() => {
    setSelectedBriefId(project.latest_brief?.id ?? project.briefs[0]?.id ?? null);
  }, [project.id, project.latest_brief?.id, project.briefs]);

  useEffect(() => {
    setDraft(activeBrief?.brief ?? null);
    setActionError(null);
  }, [activeBrief?.id, activeBrief?.version, activeBrief?.brief]);

  const runAction = async (
    key: string,
    fn: () => Promise<ContentBriefDto | void>,
    successMsg: string,
  ) => {
    setBusyAction(key);
    setActionError(null);
    setActionSuccess(null);
    try {
      const updated = await fn();
      await onRefresh();
      if (updated) {
        setSelectedBriefId(updated.id);
      }
      setActionSuccess(successMsg);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "خطا در انجام عملیات");
    } finally {
      setBusyAction(null);
    }
  };

  const projMeta = PROJECT_STATUS_META[project.status];

  return (
    <div className="space-y-4">
      <SectionCard
        title={project.title}
        description={`زبان: ${project.language} • وضعیت پروژه: ${projMeta.label}`}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge tone={projMeta.tone}>{projMeta.label}</StatusBadge>
            {project.approved_brief_id && (
              <Button size="sm" variant="outline" asChild>
                <Link to="/production" search={{ projectId: project.id } as never}>
                  تولید مقاله (CP-02)
                </Link>
              </Button>
            )}
            <Button
              size="sm"
              disabled={busyAction !== null}
              onClick={() =>
                void runAction(
                  "generate",
                  () => icpeClient.generateBrief(project.id),
                  "بریف هوشمند با موفقیت تولید شد.",
                )
              }
            >
              {busyAction === "generate" ? (
                <Loader2 className="size-4 animate-spin" />
              ) : (
                <Sparkles className="size-4" />
              )}
              {activeBrief ? "تولید نسخه جدید بریف" : "تولید بریف با هوش مصنوعی"}
            </Button>
          </div>
        }
      >
        <div className="flex flex-wrap gap-2">
          {project.keywords.map((kw) => (
            <StatusBadge key={kw.id} tone={kw.role === "primary" ? "primary" : "neutral"}>
              {kw.keyword} {kw.role === "primary" ? "(اصلی)" : ""}
            </StatusBadge>
          ))}
        </div>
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

      {!activeBrief || !draft ? (
        <SectionCard title="بریف محتوا">
          <p className="text-sm text-muted-foreground">
            هنوز بریفی برای این پروژه تولید نشده است. برای شروع، دکمه «تولید بریف با هوش مصنوعی» را
            بزنید.
          </p>
        </SectionCard>
      ) : (
        <SectionCard
          title={`بریف محتوا (نسخه ${faNumber(activeBrief.version)})`}
          {...(approvedBrief && approvedBrief.id !== activeBrief.id
            ? {
                description: `نسخه تأییدشده فعلی برای CP-02: نسخه ${faNumber(approvedBrief.version)}`,
              }
            : {})}
          actions={
            <div className="flex flex-wrap items-center gap-2">
              {project.briefs.length > 1 && (
                <Select
                  dir="rtl"
                  value={activeBrief.id}
                  onValueChange={(id) => setSelectedBriefId(id)}
                >
                  <SelectTrigger className="h-8 w-44 text-xs" aria-label="انتخاب نسخه بریف">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {project.briefs.map((b) => (
                      <SelectItem key={b.id} value={b.id}>
                        نسخه {faNumber(b.version)} ({BRIEF_STATUS_META[b.status].label})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
              <StatusBadge tone={BRIEF_STATUS_META[activeBrief.status].tone}>
                {BRIEF_STATUS_META[activeBrief.status].label}
              </StatusBadge>
              {activeBrief.eligible_for_production && activeBrief.status === "approved" && (
                <StatusBadge tone="success">آماده برای تولید محتوا (CP-02)</StatusBadge>
              )}
              <Button size="sm" variant="ghost" onClick={() => setAdvancedMode((v) => !v)}>
                {advancedMode ? "نمای ساده" : "جزئیات پیشرفته سئو و هزینه"}
              </Button>
            </div>
          }
        >
          <div className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="brief-suggested-title">عنوان پیشنهادی</Label>
                <Input
                  id="brief-suggested-title"
                  value={draft.suggested_title}
                  onChange={(e) => setDraft({ ...draft, suggested_title: e.target.value })}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="brief-intent">هدف جستجو (Intent)</Label>
                <Input
                  id="brief-intent"
                  value={draft.search_intent}
                  onChange={(e) => setDraft({ ...draft, search_intent: e.target.value })}
                />
              </div>
              <div className="space-y-1.5 sm:col-span-2">
                <Label htmlFor="brief-search-goal">هدف محتوا</Label>
                <Textarea
                  id="brief-search-goal"
                  rows={2}
                  value={draft.search_goal}
                  onChange={(e) => setDraft({ ...draft, search_goal: e.target.value })}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="brief-audience">مخاطب هدف</Label>
                <Input
                  id="brief-audience"
                  value={draft.target_audience}
                  onChange={(e) => setDraft({ ...draft, target_audience: e.target.value })}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="brief-tone">لحن و سبک نگارش</Label>
                <Input
                  id="brief-tone"
                  value={draft.tone_and_style}
                  onChange={(e) => setDraft({ ...draft, tone_and_style: e.target.value })}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="brief-words">تعداد کلمات پیشنهادی</Label>
                <Input
                  id="brief-words"
                  type="number"
                  min={100}
                  max={30000}
                  value={draft.suggested_word_count}
                  onChange={(e) =>
                    setDraft({ ...draft, suggested_word_count: Number(e.target.value) || 1000 })
                  }
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="brief-outline">ساختار و سرفصل‌ها (هر خط یک سرفصل)</Label>
              <Textarea
                id="brief-outline"
                rows={4}
                value={draft.outline.map((item) => item.heading).join("\n")}
                onChange={(e) => {
                  const lines = e.target.value
                    .split("\n")
                    .map((l) => l.trim())
                    .filter(Boolean);
                  setDraft({
                    ...draft,
                    outline: lines.map((heading, idx) => ({
                      level: draft.outline[idx]?.level ?? "h2",
                      heading,
                      notes: draft.outline[idx]?.notes ?? "",
                    })),
                  });
                }}
              />
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="brief-questions">پرسش‌های کلیدی کاربران (هر خط یک مورد)</Label>
                <Textarea
                  id="brief-questions"
                  rows={3}
                  value={draft.questions_to_answer.join("\n")}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      questions_to_answer: e.target.value
                        .split("\n")
                        .map((s) => s.trim())
                        .filter(Boolean),
                    })
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="brief-entities">موجودیت‌ها و اصطلاحات مهم (هر خط یک مورد)</Label>
                <Textarea
                  id="brief-entities"
                  rows={3}
                  value={draft.entities_and_terms.join("\n")}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      entities_and_terms: e.target.value
                        .split("\n")
                        .map((s) => s.trim())
                        .filter(Boolean),
                    })
                  }
                />
              </div>
            </div>

            {advancedMode && (
              <div className="space-y-4 border-t pt-4">
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <Label htmlFor="brief-seo-title">عنوان سئو (SEO Title)</Label>
                    <Input
                      id="brief-seo-title"
                      value={draft.seo_title}
                      onChange={(e) => setDraft({ ...draft, seo_title: e.target.value })}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="brief-meta-desc">توضیحات متا (Meta Description)</Label>
                    <Input
                      id="brief-meta-desc"
                      value={draft.meta_description}
                      onChange={(e) => setDraft({ ...draft, meta_description: e.target.value })}
                    />
                  </div>
                </div>

                <div className="rounded-lg bg-muted/40 p-3 text-xs text-muted-foreground">
                  <p>
                    ارائه‌دهنده / مدل:{" "}
                    <strong className="text-foreground">
                      {activeBrief.ai_provider_name ?? "نامشخص"} /{" "}
                      {activeBrief.ai_model_key ?? "نامشخص"}
                    </strong>
                  </p>
                  <p className="mt-1">
                    توکن ورودی / خروجی:{" "}
                    {activeBrief.input_tokens !== null
                      ? faNumber(activeBrief.input_tokens)
                      : "نامشخص"}{" "}
                    /{" "}
                    {activeBrief.output_tokens !== null
                      ? faNumber(activeBrief.output_tokens)
                      : "نامشخص"}{" "}
                    • هزینه:{" "}
                    {activeBrief.measured_cost_usd !== null
                      ? `$${activeBrief.measured_cost_usd} (واقعی)`
                      : activeBrief.estimated_cost_usd !== null
                        ? `$${activeBrief.estimated_cost_usd} (تخمینی)`
                        : "نامشخص"}
                  </p>
                </div>
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2 border-t pt-4">
              <Button
                variant="outline"
                disabled={busyAction !== null}
                onClick={() =>
                  void runAction(
                    "save",
                    () => icpeClient.updateBrief(project.id, activeBrief.id, draft),
                    "نسخه جدید بریف با موفقیت ذخیره شد.",
                  )
                }
              >
                ذخیره ویرایش‌ها
              </Button>

              {(activeBrief.status === "draft" || activeBrief.status === "rejected") && (
                <Button
                  disabled={busyAction !== null}
                  onClick={() =>
                    void runAction(
                      "submit",
                      async () => {
                        await icpeClient.submitBrief(project.id, activeBrief.id);
                      },
                      "بریف برای تأیید انسانی ارسال شد.",
                    )
                  }
                >
                  <Send className="size-4" />
                  ارسال برای تأیید
                </Button>
              )}

              {activeBrief.status === "pending_approval" && (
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
                        async () => {
                          await icpeClient.decideBrief(
                            project.id,
                            activeBrief.id,
                            "approved",
                            decisionNote || undefined,
                          );
                        },
                        "بریف تأیید شد و برای تولید محتوا (CP-02) آماده است.",
                      )
                    }
                  >
                    <CheckCircle2 className="size-4" />
                    تأیید بریف
                  </Button>
                  <Button
                    variant="destructive"
                    disabled={busyAction !== null}
                    onClick={() =>
                      void runAction(
                        "reject",
                        async () => {
                          await icpeClient.decideBrief(
                            project.id,
                            activeBrief.id,
                            "rejected",
                            decisionNote || undefined,
                          );
                        },
                        "بریف رد شد.",
                      )
                    }
                  >
                    <XCircle className="size-4" />
                    رد بریف
                  </Button>
                </div>
              )}
            </div>
          </div>
        </SectionCard>
      )}
    </div>
  );
}
