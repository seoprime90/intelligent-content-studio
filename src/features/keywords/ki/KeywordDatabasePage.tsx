import { useState } from "react";
import { DemoBadge } from "@/components/common/DemoBadge";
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
import { faNumber } from "@/lib/format";
import type { KeywordRecord, KeywordStatus, SearchIntent } from "@/types/domain";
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
const BANDS: Record<string, [number, number]> = {
  "1-3": [1, 3],
  "4-10": [3.01, 10],
  "11-20": [10.01, 20],
  "20+": [20.01, Infinity],
};
type SortKey = "keyword" | "clicks" | "impressions" | "ctr" | "position" | "score";

type Row = KeywordRecord & {
  intent: SearchIntent | null;
  clusterName: string | null;
  page: string | null;
};

export function KeywordDatabasePage() {
  return (
    <KiPage
      title="پایگاه کلمات کلیدی"
      description="کلمات کلیدی سایت فعال با معیارهای Search Console، هدف جستجو و خوشه (نمایشی)."
    >
      {(ws) => <KeywordBody ws={ws} />}
    </KiPage>
  );
}

/** Joins keyword rows with final intent, cluster name and page title (same site only). */
export function keywordRows(ws: SiteWorkspace): Row[] {
  return ws.keywords.map((k) => ({
    ...k,
    intent:
      ws.intents.find((i) => i.targetType === "keyword" && i.targetId === k.id)?.finalIntent ??
      null,
    clusterName: ws.clusters.find((c) => c.id === k.clusterId)?.name ?? null,
    page: ws.inventory.find((c) => c.id === k.contentId)?.title ?? null,
  }));
}

function KeywordBody({ ws }: { ws: SiteWorkspace }) {
  const { act } = useKiWorkspace();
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
  const reset = (fn: () => void) => {
    fn();
    setPage(1);
  };

  const rows = keywordRows(ws);
  const result = queryRows(rows, {
    search,
    searchText: (r) => r.keyword,
    filters: [
      (r) => intent === ALL || r.intent === intent,
      (r) => cluster === ALL || r.clusterId === cluster,
      (r) => assoc === ALL || r.association === assoc,
      (r) => status === ALL || r.status === status,
      (r) =>
        band === ALL ||
        (!!r.gsc && r.gsc.position >= BANDS[band]![0] && r.gsc.position <= BANDS[band]![1]),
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
  const open = rows.find((r) => r.id === openId) ?? null;
  const h = (label: string, k: SortKey) => (
    <SortHeader label={label} k={k} sort={sort} onSort={setSort} />
  );

  return (
    <>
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
          options={Object.keys(BANDS).map((b) => ({ value: b, label: b }))}
        />
      </Toolbar>

      <TableFrame>
        <Table>
          <TableHeader>
            <TableRow>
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
            {result.rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={11} className="py-10 text-center text-muted-foreground">
                  کلمه‌ای با این فیلترها پیدا نشد.
                </TableCell>
              </TableRow>
            )}
            {result.rows.map((r) => (
              <TableRow key={r.id} className="cursor-pointer" onClick={() => setOpenId(r.id)}>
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
                    onValueChange={(v) =>
                      act({ type: "kwStatus", id: r.id, status: v as KeywordStatus })
                    }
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
                <SheetDescription>جزئیات کلمه کلیدی (نمایشی)</SheetDescription>
              </SheetHeader>
              <div className="mt-4 space-y-4 text-sm">
                <DemoBadge />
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
                  <dt className="text-muted-foreground">حجم جستجو</dt>
                  <dd>
                    <UnavailableValue reason={VOLUME_REASON} />
                  </dd>
                </dl>
                <p className="text-xs leading-6 text-muted-foreground">
                  امتیاز فرصت ({faNumber(open.opportunityScore)}) یک معیار نمایشی است و از مدل واقعی
                  محاسبه نشده است. {VOLUME_REASON}
                </p>
              </div>
            </>
          )}
        </SheetContent>
      </Sheet>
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
