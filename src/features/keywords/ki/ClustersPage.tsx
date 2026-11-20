import { useEffect, useState } from "react";
import { History, Plus, Undo2, Merge, AlertTriangle } from "lucide-react";
import { DemoBadge } from "@/components/common/DemoBadge";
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
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { faDate, faNumber } from "@/lib/format";
import type { ClusterStatus, SearchIntent, TopicCluster } from "@/types/domain";
import type { SiteWorkspace } from "./kiReducers";
import { useKiWorkspace } from "./KiDataContext";
import { ConfidenceMeter, DemoNotice, INTENT_META, INTENTS, KiPage } from "./shared";

const STATUS: Record<ClusterStatus, { label: string; tone: "neutral" | "success" | "danger" }> = {
  suggested: { label: "پیشنهادی", tone: "neutral" },
  approved: { label: "تأییدشده", tone: "success" },
  rejected: { label: "ردشده", tone: "danger" },
};
const INTENT_BAR: Record<SearchIntent, string> = {
  informational: "bg-info",
  commercial: "bg-warning",
  transactional: "bg-success",
  navigational: "bg-primary",
};
const now = () => new Date().toISOString();

export function ClustersPage() {
  return (
    <KiPage
      title="خوشه‌بندی موضوعی"
      description="خوشه‌های پیشنهادی کلمات کلیدی سایت فعال؛ بررسی، ادغام، جداسازی و ویرایش (نمایشی)."
    >
      {(ws) => <ClustersBody ws={ws} />}
    </KiPage>
  );
}

function intentMix(ws: SiteWorkspace, c: TopicCluster) {
  const mix = Object.fromEntries(INTENTS.map((i) => [i, 0])) as Record<SearchIntent, number>;
  for (const id of c.keywordIds) {
    const i = ws.intents.find((x) => x.targetType === "keyword" && x.targetId === id);
    if (i) mix[i.finalIntent]++;
  }
  return mix;
}

function ClustersBody({ ws }: { ws: SiteWorkspace }) {
  const { act } = useKiWorkspace();
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [openId, setOpenId] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"merge" | "create" | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const done = (msg: string) => setNotice(`${msg} — فقط در حالت نمایشی ذخیره شد.`);
  const open = ws.clusters.find((c) => c.id === openId) ?? null;

  return (
    <>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Button size="sm" onClick={() => setDialog("create")}>
          <Plus className="size-4" /> خوشه جدید
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={picked.size < 2}
          onClick={() => setDialog("merge")}
        >
          <Merge className="size-4" /> ادغام انتخاب‌شده‌ها ({faNumber(picked.size)})
        </Button>
        <Button
          size="sm"
          variant="ghost"
          disabled={ws.past.length === 0}
          onClick={() => {
            act({ type: "clusterUndo" });
            done("آخرین تغییر بازگردانی شد");
          }}
        >
          <Undo2 className="size-4" /> بازگردانی آخرین تغییر
        </Button>
        <StatusBadge tone="primary" className="ms-auto">
          نسخه {faNumber(ws.version)}
        </StatusBadge>
        <DemoBadge />
      </div>
      <DemoNotice text={notice} />

      <div className="mt-2 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {ws.clusters.map((c) => {
          const mix = intentMix(ws, c);
          const total = c.keywordIds.length;
          return (
            <article key={c.id} className="rounded-xl border bg-card p-4 shadow-card">
              <div className="flex items-start gap-3">
                <Checkbox
                  aria-label={`انتخاب ${c.name} برای ادغام`}
                  checked={picked.has(c.id)}
                  onCheckedChange={(v) =>
                    setPicked((s) => {
                      const n = new Set(s);
                      if (v) n.add(c.id);
                      else n.delete(c.id);
                      return n;
                    })
                  }
                  className="mt-1"
                />
                <button
                  type="button"
                  onClick={() => setOpenId(c.id)}
                  className="flex-1 text-start focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="font-semibold">{c.name}</h3>
                    <StatusBadge tone={STATUS[c.status].tone}>{STATUS[c.status].label}</StatusBadge>
                  </div>
                  <p className="mt-1 text-xs text-muted-foreground">موضوع اصلی: {c.primaryTopic}</p>
                  <div className="mt-3 flex items-center justify-between text-sm">
                    <span>{faNumber(total)} کلمه</span>
                    <ConfidenceMeter value={c.confidence} />
                  </div>
                  <div
                    className="mt-3 flex h-2 overflow-hidden rounded-full bg-muted"
                    aria-label="ترکیب هدف جستجو"
                  >
                    {INTENTS.map((i) =>
                      mix[i] ? (
                        <span
                          key={i}
                          className={INTENT_BAR[i]}
                          style={{ width: `${(mix[i] / total) * 100}%` }}
                          title={`${INTENT_META[i].label}: ${mix[i]}`}
                        />
                      ) : null,
                    )}
                  </div>
                  {total === 0 && (
                    <p className="mt-2 flex items-center gap-1 text-xs text-warning">
                      <AlertTriangle className="size-3.5" /> این خوشه کلمه‌ای ندارد
                    </p>
                  )}
                </button>
              </div>
            </article>
          );
        })}
      </div>

      <div className="mt-4 flex flex-wrap gap-3 text-xs text-muted-foreground">
        {INTENTS.map((i) => (
          <span key={i} className="inline-flex items-center gap-1">
            <span className={`size-2 rounded-full ${INTENT_BAR[i]}`} /> {INTENT_META[i].label}
          </span>
        ))}
      </div>

      <SectionCard
        title="تاریخچه تغییرات"
        description="هر تغییر یک نسخه تازه می‌سازد (فقط در این نشست)."
        className="mt-6"
        actions={<History className="size-4 text-muted-foreground" />}
      >
        {ws.history.length === 0 ? (
          <p className="text-sm text-muted-foreground">هنوز تغییری ثبت نشده است.</p>
        ) : (
          <ol className="space-y-2 text-sm">
            {ws.history.map((h) => (
              <li key={h.version} className="flex flex-wrap items-center gap-2">
                <StatusBadge tone="primary">نسخه {faNumber(h.version)}</StatusBadge>
                <span>{h.summary}</span>
                <span className="text-xs text-muted-foreground">{faDate(h.at)}</span>
              </li>
            ))}
          </ol>
        )}
      </SectionCard>

      <NameDialog
        open={dialog === "merge"}
        title="ادغام خوشه‌ها"
        description={`${faNumber(picked.size)} خوشه در یک خوشه ادغام می‌شوند.`}
        withTopic={false}
        initial={ws.clusters.find((c) => picked.has(c.id))?.name ?? ""}
        onClose={() => setDialog(null)}
        onSubmit={(name) => {
          act({
            type: "clusterMerge",
            ids: ws.clusters.filter((c) => picked.has(c.id)).map((c) => c.id),
            name,
            at: now(),
          });
          setPicked(new Set());
          done("خوشه‌ها ادغام شدند");
        }}
      />
      <NameDialog
        open={dialog === "create"}
        title="خوشه جدید"
        description="یک خوشه خالی بسازید و سپس کلمات را به آن منتقل کنید."
        withTopic
        initial=""
        onClose={() => setDialog(null)}
        onSubmit={(name, topic) => {
          act({ type: "clusterCreate", name, primaryTopic: topic, at: now() });
          done("خوشه ساخته شد");
        }}
      />

      <Sheet open={!!open} onOpenChange={(o) => !o && setOpenId(null)}>
        <SheetContent side="left" className="w-full overflow-y-auto sm:max-w-lg">
          {open && <ClusterDetail key={open.id} ws={ws} cluster={open} onDone={done} />}
        </SheetContent>
      </Sheet>
    </>
  );
}

function NameDialog({
  open,
  title,
  description,
  withTopic,
  initial,
  onClose,
  onSubmit,
}: {
  open: boolean;
  title: string;
  description: string;
  withTopic: boolean;
  initial: string;
  onClose: () => void;
  onSubmit: (name: string, topic: string) => void;
}) {
  const [name, setName] = useState(initial);
  const [topic, setTopic] = useState("");
  useEffect(() => {
    if (open) setName(initial);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- prefill only when the dialog opens
  }, [open]);
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader className="text-start">
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (!name.trim()) return;
            onSubmit(name, topic);
            setName("");
            setTopic("");
            onClose();
          }}
        >
          <div className="space-y-1">
            <Label htmlFor="cl-name">نام خوشه</Label>
            <Input id="cl-name" value={name} onChange={(e) => setName(e.target.value)} autoFocus />
          </div>
          {withTopic && (
            <div className="space-y-1">
              <Label htmlFor="cl-topic">موضوع اصلی</Label>
              <Input id="cl-topic" value={topic} onChange={(e) => setTopic(e.target.value)} />
            </div>
          )}
          <DialogFooter>
            <Button type="submit" disabled={!name.trim()}>
              ثبت
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ClusterDetail({
  ws,
  cluster,
  onDone,
}: {
  ws: SiteWorkspace;
  cluster: TopicCluster;
  onDone: (m: string) => void;
}) {
  const { act } = useKiWorkspace();
  const [name, setName] = useState(cluster.name);
  const [topic, setTopic] = useState(cluster.primaryTopic);
  const [splitIds, setSplitIds] = useState<Set<string>>(new Set());
  const [splitName, setSplitName] = useState("");
  const kws = ws.keywords.filter((k) => cluster.keywordIds.includes(k.id));
  const others = ws.clusters.filter((c) => c.id !== cluster.id);
  const canSplit = splitIds.size > 0 && splitIds.size < kws.length && splitName.trim().length > 0;

  return (
    <>
      <SheetHeader className="text-start">
        <SheetTitle>{cluster.name}</SheetTitle>
        <SheetDescription>{faNumber(kws.length)} کلمه کلیدی</SheetDescription>
      </SheetHeader>
      <div className="mt-4 space-y-5 text-sm">
        <DemoBadge label="خوشه پیشنهادی نمایشی — تولیدشده توسط AI نیست" />
        <form
          className="grid gap-3 sm:grid-cols-2"
          onSubmit={(e) => {
            e.preventDefault();
            act({ type: "clusterEdit", id: cluster.id, name, primaryTopic: topic, at: now() });
            onDone("خوشه ویرایش شد");
          }}
        >
          <div className="space-y-1">
            <Label htmlFor="ed-name">نام</Label>
            <Input id="ed-name" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div className="space-y-1">
            <Label htmlFor="ed-topic">موضوع اصلی</Label>
            <Input id="ed-topic" value={topic} onChange={(e) => setTopic(e.target.value)} />
          </div>
          <Button
            type="submit"
            size="sm"
            variant="secondary"
            disabled={!name.trim() || (name === cluster.name && topic === cluster.primaryTopic)}
            className="sm:col-span-2 sm:justify-self-start"
          >
            ذخیره ویرایش
          </Button>
        </form>

        <div className="flex flex-wrap gap-2">
          {(["approved", "rejected", "suggested"] as ClusterStatus[]).map((s) => (
            <Button
              key={s}
              size="sm"
              variant={cluster.status === s ? "default" : "outline"}
              disabled={cluster.status === s}
              onClick={() => {
                act({ type: "clusterStatus", id: cluster.id, status: s, at: now() });
                onDone("وضعیت خوشه تغییر کرد");
              }}
            >
              {STATUS[s].label}
            </Button>
          ))}
        </div>

        <div>
          <h3 className="mb-2 font-semibold">کلمات خوشه</h3>
          {kws.length === 0 ? (
            <p className="text-muted-foreground">این خوشه کلمه‌ای ندارد.</p>
          ) : (
            <ul className="divide-y rounded-lg border">
              {kws.map((k) => (
                <li key={k.id} className="flex items-center gap-2 px-3 py-2">
                  <Checkbox
                    aria-label={`انتخاب ${k.keyword} برای جداسازی`}
                    checked={splitIds.has(k.id)}
                    onCheckedChange={(v) =>
                      setSplitIds((s) => {
                        const n = new Set(s);
                        if (v) n.add(k.id);
                        else n.delete(k.id);
                        return n;
                      })
                    }
                  />
                  <span className="flex-1">{k.keyword}</span>
                  <Select
                    dir="rtl"
                    value=""
                    onValueChange={(to) => {
                      act({ type: "clusterMove", keywordId: k.id, toClusterId: to, at: now() });
                      onDone(`«${k.keyword}» منتقل شد`);
                    }}
                  >
                    <SelectTrigger className="h-8 w-32 text-xs" aria-label={`انتقال ${k.keyword}`}>
                      <SelectValue placeholder="انتقال به…" />
                    </SelectTrigger>
                    <SelectContent>
                      {others.map((c) => (
                        <SelectItem key={c.id} value={c.id}>
                          {c.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </li>
              ))}
            </ul>
          )}
        </div>

        <fieldset className="space-y-2 rounded-lg border p-3">
          <legend className="px-1 font-semibold">جداسازی</legend>
          <p className="text-xs text-muted-foreground">
            {faNumber(splitIds.size)} کلمه انتخاب شده؛ دست‌کم یک کلمه باید در خوشه بماند.
          </p>
          <Label htmlFor="sp-name">نام خوشه جدید</Label>
          <Input id="sp-name" value={splitName} onChange={(e) => setSplitName(e.target.value)} />
          <Button
            size="sm"
            variant="secondary"
            disabled={!canSplit}
            onClick={() => {
              act({
                type: "clusterSplit",
                clusterId: cluster.id,
                keywordIds: [...splitIds],
                name: splitName,
                at: now(),
              });
              setSplitIds(new Set());
              setSplitName("");
              onDone("خوشه جداسازی شد");
            }}
          >
            جداسازی
          </Button>
        </fieldset>
      </div>
    </>
  );
}
