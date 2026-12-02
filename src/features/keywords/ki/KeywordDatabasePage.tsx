import { useState } from "react";
import { useNavigate } from "@tanstack/react-router";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { DemoBadge } from "@/components/common/DemoBadge";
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
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { icpeClient, type KeywordWorkspaceItem } from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";
import type {
  KeywordAssociation,
  KeywordRecord,
  KeywordStatus,
  PageKeywordMapping,
  SearchIntent,
} from "@/types/domain";
import { useSites } from "../SiteContext";
import type { SiteWorkspace } from "./kiReducers";
import { useKiWorkspace } from "./KiDataContext";
import {
  ALL,
  FilterSelect,
  INTENT_META,
  INTENTS,
  IntentBadge,
  KiPage,
  Pager,
  SortHeader,
  TableFrame,
  Toolbar,
  UnavailableValue,
} from "./shared";
import { queryRows, type SortDir } from "./tableQuery";

const VOLUME_REASON = "حجم جستجو از Search Console در دسترس نیست و منبع دیگری متصل نشده است.";
const ASSOC = { primary: "اصلی", secondary: "فرعی", unassigned: "بدون صفحه" } as const;
const STATUS: Record<KeywordStatus, string> = {
  tracked: "ردیابی",
  new: "جدید",
  ignored: "نادیده",
};
const POSITION_BANDS = ["1-3", "4-10", "11-20", "20+"] as const;
type PositionBand = (typeof POSITION_BANDS)[number];

const SOURCE_LABELS: Record<string, string> = {
  gsc: "Google Search Console",
  wordpress: "WordPress",
  manual: "ثبت دستی",
};

export function matchesPositionBand(position: number, band: PositionBand): boolean {
  if (band === "1-3") return position >= 1 && position <= 3;
  if (band === "4-10") return position > 3 && position <= 10;
  if (band === "11-20") return position > 10 && position <= 20;
  return position > 20;
}

type SortKey = "keyword" | "clicks" | "impressions" | "ctr" | "position" | "score";

type Row = KeywordRecord & {
  intent: SearchIntent | null;
  clusterName: string | null;
  page: string | null;
  sourceName?: string | undefined;
  opportunityBreakdown?: Record<string, number>;
  mappings?: PageKeywordMapping[];
  gscPeriodStart?: string | null;
  gscPeriodEnd?: string | null;
};

export function KeywordDatabasePage() {
  const { mode } = useSites();
  return (
    <KiPage
      title="پایگاه کلمات کلیدی"
      description={
        mode === "live"
          ? "کلمات کلیدی سایت فعال با معیارهای Search Console، هدف جستجو، خوشه‌بندی و امتیاز فرصت."
          : "کلمات کلیدی سایت فعال با معیارهای Search Console، هدف جستجو و خوشه (نمایشی)."
      }
    >
      {(ws) => <KeywordBody ws={ws} />}
    </KiPage>
  );
}

/** Joins demo keyword rows with final intent, cluster name and page title (same site only). */
function keywordRows(ws: SiteWorkspace): Row[] {
  return ws.keywords.map((k) => ({
    ...k,
    intent:
      ws.intents.find((i) => i.targetType === "keyword" && i.targetId === k.id)?.finalIntent ??
      null,
    clusterName: ws.clusters.find((c) => c.id === k.clusterId)?.name ?? null,
    page: ws.inventory.find((c) => c.id === k.contentId)?.title ?? null,
  }));
}

function mapLiveKeywordRow(k: KeywordWorkspaceItem, ws: SiteWorkspace): Row {
  return {
    ...k,
    sourceName: k.sourceName,
    clusterName: k.clusterName ?? ws.clusters.find((c) => c.id === k.clusterId)?.name ?? null,
    page:
      k.mappings.find((m) => m.pageId === k.contentId)?.pageTitle ??
      ws.inventory.find((c) => c.id === k.contentId)?.title ??
      null,
  };
}

function KeywordBody({ ws }: { ws: SiteWorkspace }) {
  const { mode, activeSite } = useSites();
  const { act } = useKiWorkspace();
  const queryClient = useQueryClient();
  const isLive = mode === "live";

  const [search, setSearch] = useState("");
  const [intent, setIntent] = useState(ALL);
  const [cluster, setCluster] = useState(ALL);
  const [assoc, setAssoc] = useState(ALL);
  const [status, setStatus] = useState(ALL);
  const [band, setBand] = useState(ALL);
  const [sort, setSort] = useState<{ key: SortKey; dir: SortDir }>({ key: "score", dir: "desc" });
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [openId, setOpenId] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [createOpen, setCreateOpen] = useState(false);
  const [projectTitle, setProjectTitle] = useState("");
  const [creatingProject, setCreatingProject] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [updatingId, setUpdatingId] = useState<string | null>(null);
  const navigate = useNavigate();

  const reset = (fn: () => void) => {
    fn();
    setPage(1);
  };

  const liveQuery = useQuery({
    queryKey: [
      "icpe",
      "keywords",
      "workspace",
      ws.siteId,
      { search, intent, cluster, assoc, status, band, sort, page, pageSize },
    ],
    queryFn: () =>
      icpeClient.listKeywordsPage(ws.siteId, {
        search: search.trim() || undefined,
        intent: intent === ALL ? undefined : (intent as SearchIntent),
        clusterId: cluster === ALL ? undefined : cluster,
        association: assoc === ALL ? undefined : (assoc as KeywordAssociation),
        status: status === ALL ? undefined : (status as KeywordStatus),
        positionBand: band === ALL ? undefined : (band as PositionBand),
        sortBy: sort.key,
        sortDir: sort.dir,
        page,
        pageSize,
      }),
    enabled: isLive,
    placeholderData: keepPreviousData,
  });

  const demoRows = keywordRows(ws);
  const demoResult = queryRows(demoRows, {
    search,
    searchText: (r) => r.keyword,
    filters: [
      (r) => intent === ALL || r.intent === intent,
      (r) => cluster === ALL || r.clusterId === cluster,
      (r) => assoc === ALL || r.association === assoc,
      (r) => status === ALL || r.status === status,
      (r) => band === ALL || (!!r.gsc && matchesPositionBand(r.gsc.position, band as PositionBand)),
    ],
    sortValue: (r) =>
      sort.key === "keyword"
        ? r.keyword
        : sort.key === "score"
          ? r.opportunityScore
          : (r.gsc?.[sort.key] ?? null),
    sortDir: sort.dir,
    page,
    pageSize,
  });

  const liveRows = (liveQuery.data?.items ?? []).map((item) => mapLiveKeywordRow(item, ws));
  const result = isLive
    ? {
        rows: liveRows,
        total: liveQuery.data?.total ?? 0,
        page: liveQuery.data?.page ?? page,
        pageCount: Math.max(1, Math.ceil((liveQuery.data?.total ?? 0) / pageSize)),
      }
    : demoResult;

  const open = (isLive ? liveRows : demoRows).find((r) => r.id === openId) ?? null;

  const metricsQuery = useQuery({
    queryKey: ["icpe", "keyword-metrics", ws.siteId, open?.id],
    queryFn: () => icpeClient.getKeywordMetrics(ws.siteId, open!.id),
    enabled: isLive && Boolean(open),
  });

  const handleStatusChange = async (keywordId: string, nextStatus: KeywordStatus) => {
    setStatusError(null);
    if (!isLive) {
      act({ type: "kwStatus", id: keywordId, status: nextStatus });
      return;
    }
    setUpdatingId(keywordId);
    try {
      await icpeClient.updateKeywordStatus(ws.siteId, keywordId, nextStatus);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["icpe", "keywords"] }),
        queryClient.invalidateQueries({ queryKey: ["icpe", "dashboard", ws.siteId] }),
      ]);
    } catch (err) {
      setStatusError(err instanceof Error ? err.message : "خطا در به‌روزرسانی وضعیت کلمه کلیدی");
    } finally {
      setUpdatingId(null);
    }
  };

  const allOnPageSelected =
    result.rows.length > 0 && result.rows.every((r) => selectedIds.has(r.id));
  const toggleSelect = (id: string) =>
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const toggleSelectAllOnPage = () =>
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (allOnPageSelected) {
        result.rows.forEach((r) => next.delete(r.id));
      } else {
        result.rows.forEach((r) => next.add(r.id));
      }
      return next;
    });

  const openCreateDialog = () => {
    const firstSelected = result.rows.find((r) => selectedIds.has(r.id));
    setProjectTitle(firstSelected ? `مقاله: ${firstSelected.keyword}` : "");
    setCreateError(null);
    setCreateOpen(true);
  };

  const handleCreateProject = async () => {
    if (!isLive || selectedIds.size === 0 || !projectTitle.trim()) return;
    setCreatingProject(true);
    setCreateError(null);
    try {
      const ids = Array.from(selectedIds);
      const created = await icpeClient.createProject({
        site_id: ws.siteId,
        title: projectTitle.trim(),
        language: "fa",
        keyword_ids: ids,
        primary_keyword_id: ids[0],
      });
      setCreateOpen(false);
      setSelectedIds(new Set());
      await queryClient.invalidateQueries({ queryKey: ["icpe", "projects"] });
      void navigate({ to: "/projects", search: { projectId: created.id } as never });
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "خطا در ایجاد پروژه محتوا");
    } finally {
      setCreatingProject(false);
    }
  };

  const h = (label: string, k: SortKey) => (
    <SortHeader label={label} k={k} sort={sort} onSort={(s) => reset(() => setSort(s))} />
  );

  return (
    <>
      {isLive && activeSite && (
        <div className="mb-4 flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border bg-card px-4 py-2.5 text-xs text-muted-foreground">
          <span>
            منبع داده: <strong className="font-medium text-foreground">FastAPI / PostgreSQL</strong>
          </span>
          <span>
            آخرین همگام‌سازی:{" "}
            <strong className="font-medium text-foreground">
              {activeSite.lastSyncAt ? faDate(activeSite.lastSyncAt) : "هرگز"}
            </strong>
          </span>
        </div>
      )}

      <Toolbar
        search={search}
        onSearch={(v) => reset(() => setSearch(v))}
        placeholder="جستجوی کلمه کلیدی…"
        total={result.total}
        onClear={() =>
          reset(() => {
            setSearch("");
            setIntent(ALL);
            setCluster(ALL);
            setAssoc(ALL);
            setStatus(ALL);
            setBand(ALL);
          })
        }
      >
        <FilterSelect
          label="هدف"
          value={intent}
          onChange={(v) => reset(() => setIntent(v))}
          options={INTENTS.map((i) => ({ value: i, label: INTENT_META[i].label }))}
        />
        <FilterSelect
          label="خوشه"
          value={cluster}
          onChange={(v) => reset(() => setCluster(v))}
          options={ws.clusters.map((c) => ({ value: c.id, label: c.name }))}
        />
        <FilterSelect
          label="ارتباط"
          value={assoc}
          onChange={(v) => reset(() => setAssoc(v))}
          options={Object.entries(ASSOC).map(([value, label]) => ({ value, label }))}
        />
        <FilterSelect
          label="وضعیت"
          value={status}
          onChange={(v) => reset(() => setStatus(v))}
          options={Object.entries(STATUS).map(([value, label]) => ({ value, label }))}
        />
        <FilterSelect
          label="رتبه"
          value={band}
          onChange={(v) => reset(() => setBand(v))}
          options={POSITION_BANDS.map((b) => ({ value: b, label: b }))}
        />
      </Toolbar>

      {statusError && (
        <p role="alert" className="mb-3 text-xs text-destructive">
          {statusError}
        </p>
      )}

      {isLive && selectedIds.size > 0 && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-primary/30 bg-primary-soft px-4 py-2.5 text-sm">
          <span>{faNumber(selectedIds.size)} کلمه کلیدی انتخاب شده است</span>
          <div className="flex items-center gap-2">
            <Button size="sm" variant="ghost" onClick={() => setSelectedIds(new Set())}>
              لغو انتخاب
            </Button>
            <Button size="sm" onClick={openCreateDialog}>
              ایجاد پروژه محتوا
            </Button>
          </div>
        </div>
      )}

      <TableFrame>
        <Table>
          <TableHeader>
            <TableRow>
              {isLive && (
                <TableHead className="w-10">
                  <Checkbox
                    checked={allOnPageSelected}
                    onCheckedChange={toggleSelectAllOnPage}
                    aria-label="انتخاب همه کلمات این صفحه"
                  />
                </TableHead>
              )}
              <TableHead>{h("کلمه کلیدی", "keyword")}</TableHead>
              <TableHead>ارتباط</TableHead>
              <TableHead>هدف</TableHead>
              <TableHead>خوشه</TableHead>
              <TableHead>{h("کلیک", "clicks")}</TableHead>
              <TableHead>{h("نمایش", "impressions")}</TableHead>
              <TableHead>{h("CTR", "ctr")}</TableHead>
              <TableHead>{h("رتبه", "position")}</TableHead>
              <TableHead>{h("امتیاز فرصت", "score")}</TableHead>
              <TableHead>وضعیت</TableHead>
              <TableHead title={VOLUME_REASON}>حجم جستجو</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {isLive && liveQuery.isLoading && (
              <TableRow>
                <TableCell colSpan={12} className="py-10 text-center text-muted-foreground">
                  در حال دریافت کلمات کلیدی…
                </TableCell>
              </TableRow>
            )}
            {isLive && liveQuery.isError && (
              <TableRow>
                <TableCell colSpan={12} className="py-10 text-center text-destructive">
                  خطا در دریافت کلمات کلیدی از سرور.
                </TableCell>
              </TableRow>
            )}
            {(!isLive || (!liveQuery.isLoading && !liveQuery.isError)) &&
              result.rows.length === 0 && (
                <TableRow>
                  <TableCell
                    colSpan={isLive ? 12 : 11}
                    className="py-10 text-center text-muted-foreground"
                  >
                    کلمه‌ای با این فیلترها پیدا نشد.
                  </TableCell>
                </TableRow>
              )}
            {result.rows.map((r) => (
              <TableRow key={r.id} className="cursor-pointer" onClick={() => setOpenId(r.id)}>
                {isLive && (
                  <TableCell onClick={(e) => e.stopPropagation()}>
                    <Checkbox
                      checked={selectedIds.has(r.id)}
                      onCheckedChange={() => toggleSelect(r.id)}
                      aria-label={`انتخاب ${r.keyword}`}
                    />
                  </TableCell>
                )}
                <TableCell className="min-w-44 font-medium">{r.keyword}</TableCell>
                <TableCell className="text-xs">{ASSOC[r.association]}</TableCell>
                <TableCell>
                  <IntentBadge intent={r.intent} />
                </TableCell>
                <TableCell className="text-xs">{r.clusterName ?? "—"}</TableCell>
                <Metric v={r.gsc?.clicks} />
                <Metric v={r.gsc?.impressions} />
                <Metric v={r.gsc?.ctr} suffix="٪" />
                <Metric v={r.gsc?.position} />
                <TableCell className="tabular-nums">{faNumber(r.opportunityScore)}</TableCell>
                <TableCell onClick={(e) => e.stopPropagation()}>
                  <Select
                    dir="rtl"
                    value={r.status}
                    disabled={updatingId === r.id}
                    onValueChange={(v) => void handleStatusChange(r.id, v as KeywordStatus)}
                  >
                    <SelectTrigger className="h-8 w-24 text-xs" aria-label={`وضعیت ${r.keyword}`}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {Object.entries(STATUS).map(([v, l]) => (
                        <SelectItem key={v} value={v}>
                          {l}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </TableCell>
                <TableCell>
                  {r.searchVolume ? (
                    faNumber(r.searchVolume.value)
                  ) : (
                    <UnavailableValue reason={VOLUME_REASON} />
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableFrame>
      <Pager
        page={result.page}
        pageCount={result.pageCount}
        pageSize={pageSize}
        onPage={setPage}
        onPageSize={(n) => reset(() => setPageSize(n))}
      />

      <Sheet open={!!open} onOpenChange={(o) => !o && setOpenId(null)}>
        <SheetContent side="left" className="w-full overflow-y-auto sm:max-w-md">
          {open && (
            <>
              <SheetHeader className="text-start">
                <SheetTitle>{open.keyword}</SheetTitle>
                <SheetDescription>
                  {isLive ? "جزئیات و معیارهای کلمه کلیدی" : "جزئیات کلمه کلیدی (نمایشی)"}
                </SheetDescription>
              </SheetHeader>
              <div className="mt-4 space-y-4 text-sm">
                {!isLive && <DemoBadge />}
                <dl className="grid grid-cols-2 gap-3">
                  <dt className="text-muted-foreground">صفحه مرتبط</dt>
                  <dd>{open.page ?? "—"}</dd>
                  <dt className="text-muted-foreground">ارتباط</dt>
                  <dd>{ASSOC[open.association]}</dd>
                  <dt className="text-muted-foreground">خوشه</dt>
                  <dd>{open.clusterName ?? "—"}</dd>
                  <dt className="text-muted-foreground">هدف</dt>
                  <dd>
                    <IntentBadge intent={open.intent} />
                  </dd>
                  {isLive && open.sourceName && (
                    <>
                      <dt className="text-muted-foreground">منبع داده</dt>
                      <dd>{SOURCE_LABELS[open.sourceName] ?? open.sourceName}</dd>
                    </>
                  )}
                  <dt className="text-muted-foreground">کلیک / نمایش</dt>
                  <dd>
                    {open.gsc
                      ? `${faNumber(open.gsc.clicks)} / ${faNumber(open.gsc.impressions)}`
                      : "داده GSC موجود نیست"}
                  </dd>
                  <dt className="text-muted-foreground">CTR / رتبه</dt>
                  <dd>
                    {open.gsc ? `${faNumber(open.gsc.ctr)}٪ / ${faNumber(open.gsc.position)}` : "—"}
                  </dd>
                  {isLive && open.gscPeriodStart && open.gscPeriodEnd && (
                    <>
                      <dt className="text-muted-foreground">بازه GSC</dt>
                      <dd className="text-xs">
                        {faDate(open.gscPeriodStart)} تا {faDate(open.gscPeriodEnd)}
                      </dd>
                    </>
                  )}
                  <dt className="text-muted-foreground">حجم جستجو</dt>
                  <dd>
                    {open.searchVolume ? (
                      faNumber(open.searchVolume.value)
                    ) : (
                      <UnavailableValue reason={VOLUME_REASON} />
                    )}
                  </dd>
                  <dt className="text-muted-foreground">امتیاز فرصت</dt>
                  <dd className="tabular-nums">{faNumber(open.opportunityScore)}</dd>
                </dl>

                {isLive ? (
                  <>
                    {open.opportunityBreakdown &&
                      Object.keys(open.opportunityBreakdown).length > 0 && (
                        <div className="space-y-2 border-t pt-3">
                          <h4 className="text-xs font-medium text-muted-foreground">
                            جزئیات امتیاز فرصت
                          </h4>
                          <div className="grid grid-cols-2 gap-2 text-xs">
                            {Object.entries(open.opportunityBreakdown).map(([key, val]) => (
                              <div
                                key={key}
                                className="flex justify-between rounded-md bg-muted/50 px-2.5 py-1.5"
                              >
                                <span className="text-muted-foreground">{key}</span>
                                <span className="tabular-nums font-medium">{faNumber(val)}</span>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                    {open.mappings && open.mappings.length > 0 && (
                      <div className="space-y-2 border-t pt-3">
                        <h4 className="text-xs font-medium text-muted-foreground">
                          صفحات نگاشت‌شده
                        </h4>
                        <ul className="space-y-1.5 text-xs">
                          {open.mappings.map((m) => (
                            <li
                              key={m.id}
                              className="flex items-center justify-between gap-2 rounded-md border px-2.5 py-1.5"
                            >
                              <span className="truncate font-medium">{m.pageTitle}</span>
                              <StatusBadge tone={m.role === "primary" ? "primary" : "neutral"}>
                                {m.role === "primary" ? "اصلی" : "فرعی"}
                              </StatusBadge>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    <div className="space-y-2 border-t pt-3">
                      <h4 className="text-xs font-medium text-muted-foreground">
                        تاریخچه معیارهای Search Console
                      </h4>
                      {metricsQuery.isLoading ? (
                        <p className="text-xs text-muted-foreground">در حال بارگذاری تاریخچه…</p>
                      ) : metricsQuery.data && metricsQuery.data.length > 0 ? (
                        <ul className="space-y-1.5 text-xs">
                          {metricsQuery.data.slice(0, 6).map((pt) => (
                            <li
                              key={`${pt.metricDate}-${pt.pageId ?? "site"}`}
                              className="flex items-center justify-between rounded-md bg-muted/40 px-2.5 py-1.5 tabular-nums"
                            >
                              <span>{faDate(pt.metricDate)}</span>
                              <span>
                                {faNumber(pt.clicks)} کلیک / {faNumber(pt.impressions)} نمایش / رتبه{" "}
                                {faNumber(pt.avgPosition)}
                              </span>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p className="text-xs text-muted-foreground">
                          نقطه تاریخی برای این کلمه ثبت نشده است.
                        </p>
                      )}
                    </div>
                  </>
                ) : (
                  <p className="text-xs leading-6 text-muted-foreground">
                    امتیاز فرصت ({faNumber(open.opportunityScore)}) یک معیار نمایشی است و از مدل
                    واقعی محاسبه نشده است. {VOLUME_REASON}
                  </p>
                )}
              </div>
            </>
          )}
        </SheetContent>
      </Sheet>

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent dir="rtl">
          <DialogHeader className="text-start">
            <DialogTitle>ایجاد پروژه محتوا</DialogTitle>
            <DialogDescription>
              ساخت پروژه جدید با {faNumber(selectedIds.size)} کلمه کلیدی انتخاب‌شده برای تولید بریف
              هوشمند.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <div className="space-y-1.5">
              <Label htmlFor="cp-project-title">عنوان پروژه</Label>
              <Input
                id="cp-project-title"
                value={projectTitle}
                onChange={(e) => setProjectTitle(e.target.value)}
                placeholder="مثلاً: راهنمای جامع خرید کفش کوهنوردی"
              />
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
              disabled={creatingProject || !projectTitle.trim()}
              onClick={() => void handleCreateProject()}
            >
              {creatingProject ? "در حال ایجاد…" : "ایجاد پروژه"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function Metric({ v, suffix = "" }: { v: number | undefined; suffix?: string }) {
  return (
    <TableCell className="tabular-nums">
      {v === undefined ? (
        <span className="text-muted-foreground">—</span>
      ) : (
        `${faNumber(v)}${suffix}`
      )}
    </TableCell>
  );
}
