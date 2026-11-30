import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, History, Link2, Sparkles, XCircle } from "lucide-react";
import { DemoBadge } from "@/components/common/DemoBadge";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { icpeClient } from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";
import type { KeywordRole } from "@/types/domain";
import { useSites } from "../SiteContext";
import type { SiteWorkspace } from "./kiReducers";
import { KiPage, TableFrame } from "./shared";

export function OpportunitiesPage() {
  return (
    <KiPage
      title="نگاشت، فرصت‌ها و تاریخچه همگام‌سازی"
      description="مدیریت نگاشت چندبه‌چند کلمات کلیدی به صفحات، تشخیص هم‌پوشانی (Cannibalization)، شکاف محتوا، تأیید پیشنهادها و گزارش همگام‌سازی."
    >
      {(ws) => <OpportunitiesBody ws={ws} />}
    </KiPage>
  );
}

function OpportunitiesBody({ ws }: { ws: SiteWorkspace }) {
  const { mode } = useSites();
  const queryClient = useQueryClient();
  const isLive = mode === "live";

  const mappingsQ = useQuery({
    queryKey: ["icpe", "mappings", ws.siteId],
    queryFn: () => icpeClient.listMappings(ws.siteId),
    enabled: isLive,
  });
  const resultsQ = useQuery({
    queryKey: ["icpe", "analysis-results", ws.siteId],
    queryFn: () => icpeClient.listAnalysisResults(ws.siteId),
    enabled: isLive,
  });
  const recsQ = useQuery({
    queryKey: ["icpe", "recommendations", ws.siteId],
    queryFn: () => icpeClient.listRecommendations(ws.siteId),
    enabled: isLive,
  });
  const syncQ = useQuery({
    queryKey: ["icpe", "sync-history", ws.siteId],
    queryFn: () => icpeClient.listSyncHistory(ws.siteId),
    enabled: isLive,
  });

  const [pageId, setPageId] = useState(ws.inventory[0]?.id ?? "");
  const [keywordId, setKeywordId] = useState(ws.keywords[0]?.id ?? "");
  const [role, setRole] = useState<KeywordRole>("secondary");
  const [mapError, setMapError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);

  const refreshAll = async () => {
    await queryClient.invalidateQueries({ queryKey: ["icpe"] });
  };

  const handleAssign = async () => {
    if (!isLive || !pageId || !keywordId) return;
    setMapError(null);
    try {
      await icpeClient.assignMapping(ws.siteId, {
        pageId,
        keywordId,
        role,
        replaceExistingPrimary: false,
      });
      await refreshAll();
    } catch (err) {
      setMapError(err instanceof Error ? err.message : "خطا در ثبت نگاشت");
    }
  };

  const handleRunAnalysis = async () => {
    if (!isLive) return;
    setRunning(true);
    try {
      await icpeClient.runAnalysis(ws.siteId);
      await refreshAll();
    } finally {
      setRunning(false);
    }
  };

  const handleDecide = async (recId: string, decision: "approved" | "rejected") => {
    if (!isLive) return;
    await icpeClient.decideRecommendation(ws.siteId, recId, decision);
    await refreshAll();
  };

  return (
    <Tabs defaultValue="mappings" dir="rtl" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <TabsList>
          <TabsTrigger value="mappings">نگاشت کلمه به صفحه</TabsTrigger>
          <TabsTrigger value="analysis">هم‌پوشانی و شکاف محتوا</TabsTrigger>
          <TabsTrigger value="recommendations">تأیید پیشنهادها</TabsTrigger>
          <TabsTrigger value="sync">تاریخچه همگام‌سازی</TabsTrigger>
        </TabsList>
        {isLive && (
          <Button size="sm" onClick={() => void handleRunAnalysis()} disabled={running}>
            <Sparkles className="size-4" />
            {running ? "در حال تحلیل…" : "اجرای تحلیل سئو"}
          </Button>
        )}
      </div>

      <TabsContent value="mappings" className="space-y-4">
        <SectionCard
          title="افزودن نگاشت کلمه کلیدی به صفحه"
          description="هر صفحه حداکثر یک کلمه کلیدی اصلی (Primary) و چند کلمه فرعی (Secondary) می‌تواند داشته باشد."
          actions={isLive ? undefined : <DemoBadge />}
        >
          {!isLive ? (
            <p className="text-sm text-muted-foreground">
              در حالت نمایشی، نگاشت‌ها از داده‌های نمونه خوانده می‌شوند. برای ثبت نگاشت واقعی،
              بک‌اند FastAPI را متصل کنید.
            </p>
          ) : (
            <div className="space-y-3">
              <div className="grid gap-3 md:grid-cols-4">
                <div className="space-y-1">
                  <Label>صفحه</Label>
                  <Select dir="rtl" value={pageId} onValueChange={setPageId}>
                    <SelectTrigger className="bg-card">
                      <SelectValue placeholder="انتخاب صفحه" />
                    </SelectTrigger>
                    <SelectContent>
                      {ws.inventory.map((p) => (
                        <SelectItem key={p.id} value={p.id}>
                          {p.title}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1">
                  <Label>کلمه کلیدی</Label>
                  <Select dir="rtl" value={keywordId} onValueChange={setKeywordId}>
                    <SelectTrigger className="bg-card">
                      <SelectValue placeholder="انتخاب کلمه" />
                    </SelectTrigger>
                    <SelectContent>
                      {ws.keywords.map((k) => (
                        <SelectItem key={k.id} value={k.id}>
                          {k.keyword}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1">
                  <Label>نقش</Label>
                  <Select dir="rtl" value={role} onValueChange={(v) => setRole(v as KeywordRole)}>
                    <SelectTrigger className="bg-card">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="primary">اصلی (Primary)</SelectItem>
                      <SelectItem value="secondary">فرعی (Secondary)</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div className="flex items-end">
                  <Button onClick={() => void handleAssign()} className="w-full">
                    <Link2 className="size-4" /> ثبت نگاشت
                  </Button>
                </div>
              </div>
              {mapError && <p className="text-xs text-destructive">{mapError}</p>}
            </div>
          )}
        </SectionCard>

        <TableFrame>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>کلمه کلیدی</TableHead>
                <TableHead>صفحه</TableHead>
                <TableHead>نقش</TableHead>
                <TableHead>منبع</TableHead>
                <TableHead>وضعیت بررسی</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {isLive
                ? (mappingsQ.data ?? []).map((m) => (
                    <TableRow key={m.id}>
                      <TableCell className="font-medium">{m.keyword}</TableCell>
                      <TableCell>{m.pageTitle}</TableCell>
                      <TableCell>
                        <StatusBadge tone={m.role === "primary" ? "primary" : "neutral"}>
                          {m.role === "primary" ? "اصلی" : "فرعی"}
                        </StatusBadge>
                      </TableCell>
                      <TableCell>{m.source}</TableCell>
                      <TableCell>
                        <StatusBadge
                          tone={
                            m.reviewStatus === "approved"
                              ? "success"
                              : m.reviewStatus === "rejected"
                                ? "danger"
                                : "warning"
                          }
                        >
                          {m.reviewStatus}
                        </StatusBadge>
                      </TableCell>
                    </TableRow>
                  ))
                : ws.keywords
                    .filter((k) => k.contentId)
                    .slice(0, 15)
                    .map((k) => {
                      const pg = ws.inventory.find((p) => p.id === k.contentId);
                      return (
                        <TableRow key={k.id}>
                          <TableCell className="font-medium">{k.keyword}</TableCell>
                          <TableCell>{pg?.title ?? "—"}</TableCell>
                          <TableCell>
                            <StatusBadge tone={k.association === "primary" ? "primary" : "neutral"}>
                              {k.association === "primary" ? "اصلی" : "فرعی"}
                            </StatusBadge>
                          </TableCell>
                          <TableCell>demo</TableCell>
                          <TableCell>
                            <DemoBadge label="نمایشی" />
                          </TableCell>
                        </TableRow>
                      );
                    })}
            </TableBody>
          </Table>
        </TableFrame>
      </TabsContent>

      <TabsContent value="analysis">
        <SectionCard
          title="نتایج تحلیل هوشمندی سئو"
          description="هم‌پوشانی کلمات کلیدی (Cannibalization)، شکاف محتوا (Content Gap) و صفحات ضعیف."
          actions={isLive ? undefined : <DemoBadge />}
        >
          {!isLive ? (
            <p className="text-sm text-muted-foreground">
              تحلیل واقعی هم‌پوشانی و شکاف محتوا پس از اتصال به FastAPI و همگام‌سازی GSC/WordPress
              نمایش داده می‌شود.
            </p>
          ) : (resultsQ.data?.length ?? 0) === 0 ? (
            <p className="text-sm text-muted-foreground">
              نتیجه‌ای ثبت نشده است. دکمه «اجرای تحلیل سئو» را بزنید.
            </p>
          ) : (
            <ul className="divide-y">
              {resultsQ.data!.map((r) => (
                <li key={r.id} className="flex items-start justify-between gap-3 py-3">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <AlertTriangle className="size-4 text-warning" />
                      <p className="font-medium">{r.title}</p>
                      <StatusBadge
                        tone={
                          r.severity === "high"
                            ? "danger"
                            : r.severity === "medium"
                              ? "warning"
                              : "neutral"
                        }
                      >
                        {r.analysisType} · {r.severity}
                      </StatusBadge>
                    </div>
                    <p className="text-xs text-muted-foreground">{r.summary}</p>
                  </div>
                  <span className="text-xs tabular-nums text-muted-foreground">
                    امتیاز: {faNumber(Math.round(r.score))}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </SectionCard>
      </TabsContent>

      <TabsContent value="recommendations">
        <SectionCard
          title="پیشنهادهای در انتظار تأیید انسانی"
          description="پیشنهادهای موتور قواعد و هوش مصنوعی با تفکیک منبع و امکان تأیید یا رد."
          actions={isLive ? undefined : <DemoBadge />}
        >
          {!isLive ? (
            <p className="text-sm text-muted-foreground">
              گردش‌کار تأیید انسانی پیشنهادها در حالت اتصال به FastAPI فعال است.
            </p>
          ) : (recsQ.data?.length ?? 0) === 0 ? (
            <p className="text-sm text-muted-foreground">پیشنهادی ثبت نشده است.</p>
          ) : (
            <ul className="divide-y">
              {recsQ.data!.map((rec) => (
                <li
                  key={rec.id}
                  className="flex flex-col gap-3 py-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <p className="font-medium">{rec.title}</p>
                      <StatusBadge tone={rec.origin === "ai_generated" ? "info" : "neutral"}>
                        {rec.origin === "ai_generated" ? "پیشنهاد AI" : "موتور قواعد"}
                      </StatusBadge>
                      <StatusBadge
                        tone={
                          rec.approvalStatus === "approved"
                            ? "success"
                            : rec.approvalStatus === "rejected"
                              ? "danger"
                              : "warning"
                        }
                      >
                        {rec.approvalStatus}
                      </StatusBadge>
                    </div>
                    <p className="text-xs text-muted-foreground">{rec.rationale}</p>
                  </div>
                  {rec.approvalStatus === "pending" && (
                    <div className="flex items-center gap-2">
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => void handleDecide(rec.id, "approved")}
                      >
                        <CheckCircle2 className="size-4 text-success" /> تأیید
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => void handleDecide(rec.id, "rejected")}
                      >
                        <XCircle className="size-4 text-destructive" /> رد
                      </Button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </SectionCard>
      </TabsContent>

      <TabsContent value="sync">
        <SectionCard
          title="تاریخچه همگام‌سازی"
          description="گزارش کامل اجراهای همگام‌سازی WordPress، Rank Math و Search Console."
          actions={isLive ? undefined : <DemoBadge />}
        >
          {!isLive ? (
            <p className="text-sm text-muted-foreground">
              در حالت نمایشی، همگام‌سازی واقعی انجام نمی‌شود.
            </p>
          ) : (syncQ.data?.length ?? 0) === 0 ? (
            <p className="text-sm text-muted-foreground">هنوز هیچ همگام‌سازی ثبت نشده است.</p>
          ) : (
            <ul className="divide-y">
              {syncQ.data!.map((job) => (
                <li key={job.id} className="space-y-2 py-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <History className="size-4 text-muted-foreground" />
                      <span className="font-medium">{job.jobType}</span>
                      <StatusBadge
                        tone={
                          job.status === "completed"
                            ? "success"
                            : job.status === "failed"
                              ? "danger"
                              : "warning"
                        }
                      >
                        {job.status}
                      </StatusBadge>
                    </div>
                    <span className="text-xs text-muted-foreground">
                      {faDate(job.createdAt)} · کشف‌شده: {faNumber(job.itemsDiscovered)} · ثبت‌شده:{" "}
                      {faNumber(job.itemsUpserted)}
                    </span>
                  </div>
                  {job.errorMessage && (
                    <p className="text-xs text-destructive">{job.errorMessage}</p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </SectionCard>
      </TabsContent>
    </Tabs>
  );
}
