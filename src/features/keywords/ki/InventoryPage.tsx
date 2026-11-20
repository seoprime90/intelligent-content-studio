import { useMemo, useState } from "react";
import { DemoBadge } from "@/components/common/DemoBadge";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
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
import { faDate, faNumber } from "@/lib/format";
import type { ContentItem, WpStatus } from "@/types/domain";
import type { SiteWorkspace } from "./kiReducers";
import { ALL, FilterSelect, KiPage, Pager, SortHeader, TableFrame, Toolbar } from "./shared";
import { queryRows, type SortDir } from "./tableQuery";

const WP_STATUS: Record<
  WpStatus,
  { label: string; tone: "success" | "neutral" | "warning" | "info" }
> = {
  publish: { label: "منتشرشده", tone: "success" },
  draft: { label: "پیش‌نویس", tone: "neutral" },
  pending: { label: "در انتظار بررسی", tone: "warning" },
  private: { label: "خصوصی", tone: "info" },
};
const TYPE = { post: "نوشته", page: "برگه" } as const;
type SortKey = "title" | "clicks" | "modified";

export function InventoryPage() {
  return (
    <KiPage
      title="فهرست محتوا"
      description="برگه‌ها و نوشته‌های وردپرس سایت فعال (تصویر نمایشی، بدون اتصال به وردپرس)."
    >
      {(ws) => <InventoryBody ws={ws} />}
    </KiPage>
  );
}

function InventoryBody({ ws }: { ws: SiteWorkspace }) {
  const [search, setSearch] = useState("");
  const [type, setType] = useState(ALL);
  const [status, setStatus] = useState(ALL);
  const [category, setCategory] = useState(ALL);
  const [sort, setSort] = useState<{ key: SortKey; dir: SortDir }>({
    key: "modified",
    dir: "desc",
  });
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [openId, setOpenId] = useState<string | null>(null);

  const categories = useMemo(
    () => [...new Set(ws.inventory.map((c) => c.category))],
    [ws.inventory],
  );
  const reset = (fn: () => void) => {
    fn();
    setPage(1);
  };
  const result = queryRows(ws.inventory, {
    search,
    searchText: (r) => `${r.title} ${r.slug}`,
    filters: [
      (r) => type === ALL || r.type === type,
      (r) => status === ALL || r.wpStatus === status,
      (r) => category === ALL || r.category === category,
    ],
    sortValue: (r) =>
      sort.key === "title" ? r.title : sort.key === "clicks" ? r.gscClicks : r.modifiedAt,
    sortDir: sort.dir,
    page,
    pageSize,
  });
  const allOnPage = result.rows.length > 0 && result.rows.every((r) => selected.has(r.id));
  const toggle = (id: string) =>
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });
  const open = ws.inventory.find((c) => c.id === openId) ?? null;

  return (
    <>
      <Toolbar
        search={search}
        onSearch={(v) => reset(() => setSearch(v))}
        placeholder="جستجوی عنوان یا نشانی…"
        total={result.total}
        onClear={() =>
          reset(() => {
            setSearch("");
            setType(ALL);
            setStatus(ALL);
            setCategory(ALL);
          })
        }
      >
        <FilterSelect
          label="نوع"
          value={type}
          onChange={(v) => reset(() => setType(v))}
          options={Object.entries(TYPE).map(([value, label]) => ({ value, label }))}
        />
        <FilterSelect
          label="وضعیت"
          value={status}
          onChange={(v) => reset(() => setStatus(v))}
          options={Object.entries(WP_STATUS).map(([value, m]) => ({ value, label: m.label }))}
        />
        <FilterSelect
          label="دسته"
          value={category}
          onChange={(v) => reset(() => setCategory(v))}
          options={categories.map((c) => ({ value: c, label: c }))}
        />
      </Toolbar>

      <div
        className="sticky top-0 z-10 mb-3 flex flex-wrap items-center gap-3 rounded-lg border border-primary/20 bg-primary-soft px-4 py-2 text-sm"
        aria-label="دامنه انتخاب‌شده"
      >
        <span className="font-medium text-primary">
          {faNumber(selected.size)} مورد از {faNumber(ws.inventory.length)} انتخاب شده — دامنه تحلیل
        </span>
        <DemoBadge label="انتخاب نمایشی" />
        <Button
          variant="ghost"
          size="sm"
          className="ms-auto"
          disabled={selected.size === 0}
          onClick={() => setSelected(new Set())}
        >
          پاک کردن انتخاب
        </Button>
      </div>

      <TableFrame>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-10">
                <Checkbox
                  aria-label="انتخاب همه موارد این صفحه"
                  checked={allOnPage}
                  onCheckedChange={(v) =>
                    setSelected((s) => {
                      const n = new Set(s);
                      result.rows.forEach((r) => (v ? n.add(r.id) : n.delete(r.id)));
                      return n;
                    })
                  }
                />
              </TableHead>
              <TableHead>
                <SortHeader label="عنوان" k="title" sort={sort} onSort={setSort} />
              </TableHead>
              <TableHead>نشانی</TableHead>
              <TableHead>نوع</TableHead>
              <TableHead>وضعیت</TableHead>
              <TableHead>دسته</TableHead>
              <TableHead>کلمه کلیدی اصلی</TableHead>
              <TableHead>
                <SortHeader label="کلیک GSC" k="clicks" sort={sort} onSort={setSort} />
              </TableHead>
              <TableHead>
                <SortHeader label="آخرین ویرایش" k="modified" sort={sort} onSort={setSort} />
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {result.rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={9} className="py-10 text-center text-muted-foreground">
                  موردی با این فیلترها پیدا نشد.
                </TableCell>
              </TableRow>
            )}
            {result.rows.map((r) => (
              <TableRow key={r.id} className="cursor-pointer" onClick={() => setOpenId(r.id)}>
                <TableCell onClick={(e) => e.stopPropagation()}>
                  <Checkbox
                    aria-label={`انتخاب ${r.title}`}
                    checked={selected.has(r.id)}
                    onCheckedChange={() => toggle(r.id)}
                  />
                </TableCell>
                <TableCell className="min-w-48 font-medium">{r.title}</TableCell>
                <TableCell dir="ltr" className="text-start text-xs text-muted-foreground">
                  {r.slug}
                </TableCell>
                <TableCell>{TYPE[r.type]}</TableCell>
                <TableCell>
                  <StatusBadge tone={WP_STATUS[r.wpStatus].tone}>
                    {WP_STATUS[r.wpStatus].label}
                  </StatusBadge>
                </TableCell>
                <TableCell>{r.category}</TableCell>
                <TableCell className="min-w-40">{r.focusKeyword ?? "—"}</TableCell>
                <TableCell className="tabular-nums">
                  {r.gscClicks === null ? "—" : faNumber(r.gscClicks)}
                </TableCell>
                <TableCell className="whitespace-nowrap text-xs">{faDate(r.modifiedAt)}</TableCell>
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

      <ContentSheet item={open} ws={ws} onClose={() => setOpenId(null)} />
    </>
  );
}

function ContentSheet({
  item,
  ws,
  onClose,
}: {
  item: ContentItem | null;
  ws: SiteWorkspace;
  onClose: () => void;
}) {
  const kws = item ? ws.keywords.filter((k) => k.contentId === item.id) : [];
  return (
    <Sheet open={!!item} onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="left" className="w-full overflow-y-auto sm:max-w-md">
        {item && (
          <>
            <SheetHeader className="text-start">
              <SheetTitle>{item.title}</SheetTitle>
              <SheetDescription dir="ltr" className="text-start">
                {item.slug}
              </SheetDescription>
            </SheetHeader>
            <div className="mt-4 space-y-4 text-sm">
              <DemoBadge label="منبع: تصویر نمایشی وردپرس" />
              <dl className="grid grid-cols-2 gap-3">
                <dt className="text-muted-foreground">نوع</dt>
                <dd>{TYPE[item.type]}</dd>
                <dt className="text-muted-foreground">وضعیت</dt>
                <dd>{WP_STATUS[item.wpStatus].label}</dd>
                <dt className="text-muted-foreground">دسته</dt>
                <dd>{item.category}</dd>
                <dt className="text-muted-foreground">کلمه کانونی Rank Math</dt>
                <dd>{item.focusKeyword ?? "—"}</dd>
                <dt className="text-muted-foreground">کلیک GSC</dt>
                <dd>{item.gscClicks === null ? "داده‌ای نیست" : faNumber(item.gscClicks)}</dd>
                <dt className="text-muted-foreground">آخرین ویرایش</dt>
                <dd>{faDate(item.modifiedAt)}</dd>
              </dl>
              <div>
                <h3 className="mb-2 font-semibold">کلمات کلیدی مرتبط</h3>
                {kws.length === 0 ? (
                  <p className="text-muted-foreground">کلمه‌ای به این محتوا مرتبط نشده است.</p>
                ) : (
                  <ul className="space-y-1">
                    {kws.map((k) => (
                      <li key={k.id} className="flex justify-between gap-2">
                        <span>{k.keyword}</span>
                        <span className="text-xs text-muted-foreground">
                          {k.association === "primary" ? "اصلی" : "فرعی"}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          </>
        )}
      </SheetContent>
    </Sheet>
  );
}
