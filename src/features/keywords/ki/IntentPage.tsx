import { useState } from "react";
import { DemoBadge } from "@/components/common/DemoBadge";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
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
import { Textarea } from "@/components/ui/textarea";
import { faNumber } from "@/lib/format";
import type { IntentClassification, ReviewState, SearchIntent } from "@/types/domain";
import type { SiteWorkspace } from "./kiReducers";
import { useKiWorkspace } from "./KiDataContext";
import {
  ALL,
  ConfidenceMeter,
  DemoNotice,
  FilterSelect,
  INTENT_META,
  INTENTS,
  IntentBadge,
  KiPage,
  Pager,
  TableFrame,
  Toolbar,
} from "./shared";
import { queryRows } from "./tableQuery";

const REVIEW: Record<ReviewState, { label: string; tone: "neutral" | "success" | "warning" }> = {
  suggested: { label: "پیشنهادی", tone: "neutral" },
  approved: { label: "تأییدشده", tone: "success" },
  overridden: { label: "اصلاح‌شده", tone: "warning" },
};
const CONF = { high: "بالا (۸۵٪+)", mid: "متوسط", low: "پایین (زیر ۶۵٪)" } as const;
const SAVED = "فقط در حالت نمایشی ذخیره شد — با بارگذاری دوباره از بین می‌رود.";

export function IntentPage() {
  return (
    <KiPage
      title="هدف جستجو"
      description="طبقه‌بندی پیشنهادی هدف جستجو برای کلمات و صفحات سایت فعال؛ بررسی، تأیید یا اصلاح کنید."
    >
      {(ws) => <IntentBody ws={ws} />}
    </KiPage>
  );
}

function IntentBody({ ws }: { ws: SiteWorkspace }) {
  const { act } = useKiWorkspace();
  const [search, setSearch] = useState("");
  const [intent, setIntent] = useState(ALL);
  const [review, setReview] = useState(ALL);
  const [conf, setConf] = useState(ALL);
  const [target, setTarget] = useState(ALL);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [openId, setOpenId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const reset = (fn: () => void) => {
    fn();
    setPage(1);
  };

  const label = (i: IntentClassification) =>
    i.targetType === "keyword"
      ? (ws.keywords.find((k) => k.id === i.targetId)?.keyword ?? i.targetId)
      : (ws.inventory.find((c) => c.id === i.targetId)?.title ?? i.targetId);

  const result = queryRows(ws.intents, {
    search,
    searchText: label,
    filters: [
      (r) => intent === ALL || r.finalIntent === intent,
      (r) => review === ALL || r.review === review,
      (r) => target === ALL || r.targetType === target,
      (r) =>
        conf === ALL ||
        (conf === "high"
          ? r.confidence >= 0.85
          : conf === "low"
            ? r.confidence < 0.65
            : r.confidence >= 0.65 && r.confidence < 0.85),
    ],
    sortValue: (r) => r.confidence,
    sortDir: "asc",
    page,
    pageSize,
  });

  const counts = (k: "finalIntent" | "review", v: string) =>
    ws.intents.filter((i) => i[k] === v).length;
  const open = ws.intents.find((i) => i.id === openId) ?? null;
  const toggle = (id: string) =>
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });

  return (
    <>
      <div className="mb-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {INTENTS.map((i) => (
          <div key={i} className="rounded-xl border bg-card p-4 shadow-card">
            <IntentBadge intent={i} />
            <p className="mt-2 text-2xl font-bold">{faNumber(counts("finalIntent", i))}</p>
          </div>
        ))}
      </div>
      <div className="mb-4 flex flex-wrap items-center gap-2 text-sm">
        {(Object.keys(REVIEW) as ReviewState[]).map((r) => (
          <StatusBadge key={r} tone={REVIEW[r].tone}>
            {REVIEW[r].label}: {faNumber(counts("review", r))}
          </StatusBadge>
        ))}
        <DemoBadge label="بررسی نمایشی" />
      </div>

      <Toolbar
        search={search}
        onSearch={(v) => reset(() => setSearch(v))}
        placeholder="جستجوی کلمه یا صفحه…"
        total={result.total}
        onClear={() =>
          reset(() => {
            setSearch("");
            setIntent(ALL);
            setReview(ALL);
            setConf(ALL);
            setTarget(ALL);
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
          label="بررسی"
          value={review}
          onChange={(v) => reset(() => setReview(v))}
          options={Object.entries(REVIEW).map(([value, m]) => ({ value, label: m.label }))}
        />
        <FilterSelect
          label="اطمینان"
          value={conf}
          onChange={(v) => reset(() => setConf(v))}
          options={Object.entries(CONF).map(([value, label]) => ({ value, label }))}
        />
        <FilterSelect
          label="نوع هدف"
          value={target}
          onChange={(v) => reset(() => setTarget(v))}
          options={[
            { value: "keyword", label: "کلمه کلیدی" },
            { value: "content", label: "صفحه" },
          ]}
        />
      </Toolbar>

      <div className="mb-2 flex flex-wrap items-center gap-3">
        <Button
          size="sm"
          disabled={selected.size === 0}
          onClick={() => {
            act({ type: "intentApprove", ids: [...selected] });
            setSelected(new Set());
            setNotice(SAVED);
          }}
        >
          تأیید گروهی ({faNumber(selected.size)})
        </Button>
        <DemoNotice text={notice} />
      </div>

      <TableFrame>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-10" />
              <TableHead>کلمه / صفحه</TableHead>
              <TableHead>پیشنهاد</TableHead>
              <TableHead>نهایی</TableHead>
              <TableHead>اطمینان</TableHead>
              <TableHead>بررسی</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {result.rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={6} className="py-10 text-center text-muted-foreground">
                  موردی پیدا نشد.
                </TableCell>
              </TableRow>
            )}
            {result.rows.map((r) => (
              <TableRow key={r.id} className="cursor-pointer" onClick={() => setOpenId(r.id)}>
                <TableCell onClick={(e) => e.stopPropagation()}>
                  <Checkbox
                    aria-label={`انتخاب ${label(r)}`}
                    checked={selected.has(r.id)}
                    onCheckedChange={() => toggle(r.id)}
                  />
                </TableCell>
                <TableCell className="min-w-44 font-medium">
                  {label(r)}
                  <span className="ms-2 text-xs text-muted-foreground">
                    {r.targetType === "keyword" ? "کلمه" : "صفحه"}
                  </span>
                </TableCell>
                <TableCell>
                  <IntentBadge intent={r.suggested} />
                </TableCell>
                <TableCell>
                  <IntentBadge intent={r.finalIntent} />
                </TableCell>
                <TableCell>
                  <ConfidenceMeter value={r.confidence} />
                </TableCell>
                <TableCell>
                  <StatusBadge tone={REVIEW[r.review].tone}>{REVIEW[r.review].label}</StatusBadge>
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
            <IntentDetail
              key={open.id}
              item={open}
              title={label(open)}
              onApprove={() => {
                act({ type: "intentApprove", ids: [open.id] });
                setNotice(SAVED);
              }}
              onOverride={(intent, note) => {
                act({ type: "intentOverride", id: open.id, intent, note });
                setNotice(SAVED);
              }}
              onReset={() => {
                act({ type: "intentReset", id: open.id });
                setNotice(SAVED);
              }}
            />
          )}
        </SheetContent>
      </Sheet>
    </>
  );
}

function IntentDetail({
  item,
  title,
  onApprove,
  onOverride,
  onReset,
}: {
  item: IntentClassification;
  title: string;
  onApprove: () => void;
  onOverride: (i: SearchIntent, note: string) => void;
  onReset: () => void;
}) {
  const [next, setNext] = useState<SearchIntent | "">("");
  const [note, setNote] = useState("");
  const valid = next !== "" && next !== item.suggested && note.trim().length > 0;
  return (
    <>
      <SheetHeader className="text-start">
        <SheetTitle>{title}</SheetTitle>
        <SheetDescription>بررسی هدف جستجو</SheetDescription>
      </SheetHeader>
      <div className="mt-4 space-y-5 text-sm">
        <DemoBadge label="توضیح نمایشی — تولیدشده توسط AI نیست" />
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-muted-foreground">پیشنهاد:</span>
          <IntentBadge intent={item.suggested} />
          <ConfidenceMeter value={item.confidence} />
        </div>
        {item.review === "overridden" && (
          <div className="rounded-lg border border-warning/25 bg-warning-soft p-3">
            <p>
              اصلاح‌شده به <IntentBadge intent={item.finalIntent} />
            </p>
            <p className="mt-1 text-xs text-muted-foreground">دلیل: {item.overrideNote}</p>
          </div>
        )}
        <div>
          <h3 className="mb-1 font-semibold">توضیح</h3>
          <p className="leading-7 text-muted-foreground">{item.explanation}</p>
        </div>
        <div>
          <h3 className="mb-1 font-semibold">شواهد</h3>
          <ul className="list-disc space-y-1 ps-5 text-muted-foreground">
            {item.evidence.map((e) => (
              <li key={e}>{e}</li>
            ))}
          </ul>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={onApprove} disabled={item.review !== "suggested"}>
            تأیید پیشنهاد
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={onReset}
            disabled={item.review === "suggested"}
          >
            بازگشت به پیشنهاد
          </Button>
        </div>
        <fieldset className="space-y-3 rounded-lg border p-3">
          <legend className="px-1 font-semibold">اصلاح دستی</legend>
          <div className="space-y-1">
            <Label htmlFor="ov-intent">هدف جدید</Label>
            <Select dir="rtl" value={next} onValueChange={(v) => setNext(v as SearchIntent)}>
              <SelectTrigger id="ov-intent">
                <SelectValue placeholder="انتخاب هدف" />
              </SelectTrigger>
              <SelectContent>
                {INTENTS.filter((i) => i !== item.suggested).map((i) => (
                  <SelectItem key={i} value={i}>
                    {INTENT_META[i].label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="ov-note">دلیل (الزامی)</Label>
            <Textarea
              id="ov-note"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              rows={2}
            />
          </div>
          <Button
            size="sm"
            variant="secondary"
            disabled={!valid}
            onClick={() => next && onOverride(next, note)}
          >
            ثبت اصلاح
          </Button>
        </fieldset>
      </div>
    </>
  );
}
