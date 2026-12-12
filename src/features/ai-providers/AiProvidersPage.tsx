import { useCallback, useContext, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Cpu, Plus, RefreshCw, Search, Settings2, ShieldCheck, Zap } from "lucide-react";
import { useHydrated } from "@/hooks/use-hydrated";
import { AuthContext } from "@/features/auth/AuthContext";
import { isDemoModeAllowed } from "@/features/auth/demoPolicy";
import { DemoBadge } from "@/components/common/DemoBadge";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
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
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  icpeClient,
  type AiDiscoveredModelDto,
  type AiModelDto,
  type AiProviderDto,
  type AiTaskProfileDto,
  type AiUsageSummaryDto,
} from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";
import { DEMO_AI_PROVIDERS, DEMO_AI_TASK_PROFILES, DEMO_AI_USAGE } from "@/mocks/aiProviders";

const CAPABILITY_LABELS: Record<string, string> = {
  text_generation: "تولید متن",
  reasoning: "استدلال",
  structured_extraction: "استخراج ساخت‌یافته",
  classification: "طبقه‌بندی",
  decision_making: "تصمیم‌گیری (Noul/Choice)",
  scoring_ranking: "امتیازدهی و رتبه‌بندی (Score)",
  web_search: "جستجوی وب",
  image_generation: "تولید تصویر",
  image_editing: "ویرایش تصویر",
  embeddings: "بردارسازی (Embeddings)",
  seo_data: "داده‌های تخصصی سئو",
};

const HEALTH_TONE: Record<string, "success" | "warning" | "danger" | "neutral"> = {
  healthy: "success",
  degraded: "warning",
  open_circuit: "danger",
  error: "danger",
  not_configured: "neutral",
  unknown: "neutral",
};

export function AiProvidersPanel() {
  const hydrated = useHydrated();
  const auth = useContext(AuthContext);
  const isAuthReady = auth
    ? hydrated && auth.status === "authenticated" && !auth.mustChangePassword
    : hydrated;
  const queryClient = useQueryClient();
  const healthQ = useQuery({
    queryKey: ["icpe", "health"],
    queryFn: () => icpeClient.health(),
    enabled: isAuthReady,
    retry: false,
    staleTime: 20_000,
  });
  const isLive = isAuthReady && healthQ.isSuccess && healthQ.data?.database === "ok";

  const providersQ = useQuery({
    queryKey: ["icpe", "ai", "providers"],
    queryFn: () => icpeClient.listAiProviders(),
    enabled: isLive,
  });
  const profilesQ = useQuery({
    queryKey: ["icpe", "ai", "profiles"],
    queryFn: () => icpeClient.listAiTaskProfiles(),
    enabled: isLive,
  });
  const usageQ = useQuery({
    queryKey: ["icpe", "ai", "usage"],
    queryFn: () => icpeClient.getAiUsage(30),
    enabled: isLive,
  });
  const logsQ = useQuery({
    queryKey: ["icpe", "ai", "logs"],
    queryFn: () => icpeClient.listAiLogs(30),
    enabled: isLive,
  });
  const auditQ = useQuery({
    queryKey: ["icpe", "ai", "audit-logs"],
    queryFn: () => icpeClient.listAiAuditLogs(30),
    enabled: isLive,
  });

  const allowDemo = isDemoModeAllowed();
  const emptyUsage: AiUsageSummaryDto = {
    days: 30,
    total_requests: 0,
    total_input_tokens: 0,
    total_output_tokens: 0,
    measured_cost_usd: 0,
    estimated_cost_usd: 0,
    by_provider: [],
  };
  const providers = isLive ? (providersQ.data ?? []) : allowDemo ? DEMO_AI_PROVIDERS : [];
  const profiles = isLive ? (profilesQ.data ?? []) : allowDemo ? DEMO_AI_TASK_PROFILES : [];
  const usage = isLive
    ? (usageQ.data ?? (allowDemo ? DEMO_AI_USAGE : emptyUsage))
    : allowDemo
      ? DEMO_AI_USAGE
      : emptyUsage;
  const logs = isLive ? (logsQ.data ?? []) : [];
  const auditLogs = isLive ? (auditQ.data ?? []) : [];

  const [addingProvider, setAddingProvider] = useState(false);
  const [editingProvider, setEditingProvider] = useState<AiProviderDto | null>(null);
  const [editingProfile, setEditingProfile] = useState<AiTaskProfileDto | null>(null);
  const [managingModels, setManagingModels] = useState<{
    provider: AiProviderDto;
    autoDiscover: boolean;
  } | null>(null);
  const [editingModel, setEditingModel] = useState<{
    provider: AiProviderDto;
    model: AiModelDto;
  } | null>(null);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [testingModelId, setTestingModelId] = useState<string | null>(null);
  const [testingRoutingId, setTestingRoutingId] = useState<string | null>(null);
  const [defaultModelSel, setDefaultModelSel] = useState<string>("");
  const [overwriteExisting, setOverwriteExisting] = useState(false);
  const [applyingDefault, setApplyingDefault] = useState(false);
  const [testFeedback, setTestFeedback] = useState<string | null>(null);

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ["icpe", "ai"] });
  };

  const handleToggleProvider = async (p: AiProviderDto, next: boolean) => {
    if (!isLive) return;
    await icpeClient.updateAiProvider(p.id, { is_enabled: next });
    await refresh();
  };

  const handleToggleModel = async (m: AiModelDto, next: boolean) => {
    if (!isLive) return;
    await icpeClient.updateAiModel(m.id, { is_enabled: next });
    await refresh();
  };

  const handleTest = async (p: AiProviderDto) => {
    if (!isLive) return;
    setTestingId(p.id);
    setTestFeedback(null);
    try {
      const res = await icpeClient.testAiProvider(p.id);
      setTestFeedback(`${p.name}: ${res.status} — ${res.message}`);
      await refresh();
    } finally {
      setTestingId(null);
    }
  };

  const handleTestModel = async (m: AiModelDto) => {
    if (!isLive) return;
    setTestingModelId(m.id);
    setTestFeedback(null);
    try {
      const res = await icpeClient.testAiModel(m.id);
      setTestFeedback(`${m.model_key}: ${res.status} (${res.latency_ms}ms) — ${res.message}`);
      await refresh();
    } finally {
      setTestingModelId(null);
    }
  };

  const handleTestRouting = async (tp: AiTaskProfileDto) => {
    if (!isLive) return;
    setTestingRoutingId(tp.id);
    setTestFeedback(null);
    try {
      const res = await icpeClient.testAiTaskRouting(tp.id);
      const target = res.resolved_model_key
        ? `${res.resolved_provider_name ?? ""} / ${res.resolved_model_key}`
        : (res.resolved_provider_name ?? "نامشخص");
      const fbNote = res.used_fallback ? " [Fallback]" : "";
      setTestFeedback(
        `${tp.task_key}: ${res.status} (${faNumber(res.latency_ms)}ms) → ${target}${fbNote} — ${res.message}`,
      );
      await refresh();
    } finally {
      setTestingRoutingId(null);
    }
  };

  const allEnabledModels = providers.flatMap((p) =>
    p.models
      .filter((m) => m.is_enabled)
      .map((m) => ({
        key: `${p.id}::${m.id}`,
        providerId: p.id,
        providerName: p.name,
        modelId: m.id,
        modelKey: m.model_key,
      })),
  );

  const handleApplyDefaultModel = async () => {
    if (!isLive || !defaultModelSel) return;
    const [provider_id, model_id] = defaultModelSel.split("::");
    if (!provider_id || !model_id) return;
    setApplyingDefault(true);
    setTestFeedback(null);
    try {
      const res = await icpeClient.assignDefaultAiModel({
        provider_id,
        model_id,
        overwrite_existing: overwriteExisting,
      });
      setTestFeedback(
        `مدل پیش‌فرض «${res.model_key}» برای ${faNumber(res.updated_profile_keys.length)} وظیفه ثبت شد (${faNumber(res.skipped_profile_keys.length)} وظیفه بدون تغییر ماند).`,
      );
      await refresh();
    } finally {
      setApplyingDefault(false);
    }
  };

  const handlePreferenceChange = async (
    tp: AiTaskProfileDto,
    pref: AiTaskProfileDto["routing_preference"],
  ) => {
    if (!isLive) return;
    await icpeClient.updateAiTaskProfile(tp.id, { routing_preference: pref });
    await refresh();
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          {isLive ? (
            <StatusBadge tone="success">مدیریت زنده FastAPI فعال</StatusBadge>
          ) : allowDemo ? (
            <DemoBadge label="پیش‌نمایش نمایشی — بک‌اند متصل نیست" />
          ) : (
            <StatusBadge tone="danger">سرویس بک‌اند در دسترس نیست</StatusBadge>
          )}
          {testFeedback && (
            <span className="text-xs text-muted-foreground" role="status">
              {testFeedback}
            </span>
          )}
        </div>
        {isLive && (
          <Button size="sm" onClick={() => setAddingProvider(true)}>
            <Plus className="size-4" /> افزودن ارائه‌دهنده AI
          </Button>
        )}
      </div>

      <Tabs defaultValue="providers" dir="rtl" className="space-y-4">
        <TabsList>
          <TabsTrigger value="providers">ارائه‌دهندگان و مدل‌ها</TabsTrigger>
          <TabsTrigger value="routing">مسیریابی وظایف و Fallback</TabsTrigger>
          <TabsTrigger value="usage">مصرف، هزینه و لاگ‌ها</TabsTrigger>
        </TabsList>

        <TabsContent value="providers" className="space-y-4">
          <div className="grid gap-4 lg:grid-cols-2">
            {providers.map((p) => (
              <SectionCard
                key={p.id}
                title={p.name}
                description={`${p.vendor.toUpperCase()} · ${p.base_url || "نشانی تنظیم نشده"}`}
                actions={
                  <div className="flex items-center gap-2">
                    <StatusBadge tone={HEALTH_TONE[p.health_status] ?? "neutral"}>
                      {p.health_status}
                    </StatusBadge>
                    <Switch
                      checked={p.is_enabled}
                      disabled={!isLive}
                      onCheckedChange={(v) => void handleToggleProvider(p, v)}
                      aria-label={`فعال‌سازی ${p.name}`}
                    />
                  </div>
                }
              >
                <div className="space-y-3">
                  <div className="flex flex-wrap gap-1.5">
                    {p.capabilities.map((cap) => (
                      <StatusBadge key={cap} tone="info">
                        {CAPABILITY_LABELS[cap] ?? cap}
                      </StatusBadge>
                    ))}
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
                    <span>
                      اعتبارنامه:{" "}
                      {p.has_credentials ? "ثبت‌شده (رمزنگاری‌شده در سرور)" : "ثبت نشده"}
                    </span>
                    <div className="flex flex-wrap items-center gap-2">
                      {isLive && (
                        <>
                          <Button size="sm" variant="outline" onClick={() => setEditingProvider(p)}>
                            ویرایش / کلید API
                          </Button>
                          {(p.vendor === "9router" || p.vendor === "openai") && (
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={!p.has_credentials}
                              onClick={() => setManagingModels({ provider: p, autoDiscover: true })}
                            >
                              <Search className="size-3.5" /> کشف مدل‌ها
                            </Button>
                          )}
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => setManagingModels({ provider: p, autoDiscover: false })}
                          >
                            <Plus className="size-3.5" /> افزودن مدل
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            disabled={testingId === p.id}
                            onClick={() => void handleTest(p)}
                          >
                            <RefreshCw className="size-3.5" /> تست اتصال
                          </Button>
                        </>
                      )}
                    </div>
                  </div>
                  {p.models.length > 0 && (
                    <div className="rounded-lg border bg-muted/30 p-3">
                      <p className="mb-2 text-xs font-medium text-muted-foreground">
                        مدل‌های ثبت‌شده ({faNumber(p.models.length)})
                      </p>
                      <ul className="space-y-2 text-xs">
                        {p.models.map((m) => (
                          <li
                            key={m.id}
                            className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-background/70 px-2.5 py-2"
                          >
                            <div className="min-w-0 space-y-1">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-mono font-medium" dir="ltr">
                                  {m.model_key}
                                </span>
                                {m.display_name && m.display_name !== m.model_key && (
                                  <span className="text-muted-foreground">({m.display_name})</span>
                                )}
                                <StatusBadge tone={m.is_enabled ? "success" : "neutral"}>
                                  {m.is_enabled ? "فعال" : "غیرفعال"}
                                </StatusBadge>
                              </div>
                              <div className="flex flex-wrap gap-1">
                                {m.capabilities.map((cap) => (
                                  <StatusBadge key={cap} tone="info">
                                    {CAPABILITY_LABELS[cap] ?? cap}
                                  </StatusBadge>
                                ))}
                              </div>
                            </div>
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-muted-foreground">
                                کیفیت: {faNumber(m.quality_tier)}/۵
                                {m.avg_latency_ms !== null
                                  ? ` · ${faNumber(m.avg_latency_ms)}ms`
                                  : ""}
                                {m.input_cost_per_1m !== null || m.output_cost_per_1m !== null
                                  ? ` · $${m.input_cost_per_1m ?? 0}/$${m.output_cost_per_1m ?? 0} per 1M`
                                  : ""}
                              </span>
                              {isLive && (
                                <>
                                  <Switch
                                    checked={m.is_enabled}
                                    onCheckedChange={(v) => void handleToggleModel(m, v)}
                                    aria-label={`فعال‌سازی مدل ${m.model_key}`}
                                  />
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    className="h-7 px-2 text-[11px]"
                                    onClick={() => setEditingModel({ provider: p, model: m })}
                                  >
                                    ویرایش
                                  </Button>
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    className="h-7 px-2.5 text-[11px]"
                                    disabled={testingModelId === m.id}
                                    onClick={() => void handleTestModel(m)}
                                  >
                                    {testingModelId === m.id ? "در حال تست…" : "تست مدل"}
                                  </Button>
                                </>
                              )}
                            </div>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              </SectionCard>
            ))}
          </div>
        </TabsContent>

        <TabsContent value="routing" className="space-y-4">
          {isLive && allEnabledModels.length > 0 && (
            <SectionCard
              title="مدل پیش‌فرض سراسری"
              description="مدل انتخاب‌شده فقط برای وظایف سازگار اعمال می‌شود و به‌صورت پیش‌فرض وظایفی را که مدل اختصاصی دارند تغییر نمی‌دهد."
            >
              <div className="flex flex-wrap items-center gap-3">
                <Select dir="rtl" value={defaultModelSel} onValueChange={setDefaultModelSel}>
                  <SelectTrigger className="w-72 bg-card">
                    <SelectValue placeholder="انتخاب مدل پیش‌فرض…" />
                  </SelectTrigger>
                  <SelectContent>
                    {allEnabledModels.map((item) => (
                      <SelectItem key={item.key} value={item.key}>
                        {item.providerName} · {item.modelKey}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <label className="flex items-center gap-2 text-xs text-muted-foreground">
                  <Switch
                    checked={overwriteExisting}
                    onCheckedChange={setOverwriteExisting}
                    aria-label="بازنویسی وظایف دارای مدل"
                  />
                  بازنویسی وظایف دارای مدل اختصاصی
                </label>
                <Button
                  size="sm"
                  disabled={!defaultModelSel || applyingDefault}
                  onClick={() => void handleApplyDefaultModel()}
                >
                  {applyingDefault ? "در حال اعمال…" : "اعمال به وظایف سازگار"}
                </Button>
              </div>
            </SectionCard>
          )}
          <SectionCard
            title="پروفایل‌های وظیفه و قوانین مسیریابی"
            description="هر وظیفه فقط به ارائه‌دهنده و مدلی با قابلیت سازگار مسیریابی می‌شود. تست مسیریابی یک پیام کوتاه به مدل ارسال می‌کند و ممکن است هزینه API داشته باشد."
            actions={!isLive && allowDemo ? <DemoBadge /> : undefined}
            bodyClassName="p-0"
          >
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>وظیفه</TableHead>
                  <TableHead>قابلیت الزامی</TableHead>
                  <TableHead>اولویت مسیریابی</TableHead>
                  <TableHead>آستانه اطمینان</TableHead>
                  <TableHead>ارائه‌دهنده پیش‌فرض / Fallback</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {profiles.map((tp) => {
                  const defRule = tp.routing_rules[0];
                  const fbRule = tp.fallback_rules[0];
                  const defProv = providers.find((p) => p.id === defRule?.provider_id);
                  const defModel = defProv?.models.find((m) => m.id === defRule?.model_id);
                  const fbProv = providers.find((p) => p.id === fbRule?.fallback_provider_id);
                  const fbModel = fbProv?.models.find((m) => m.id === fbRule?.fallback_model_id);
                  return (
                    <TableRow key={tp.id}>
                      <TableCell>
                        <p className="font-medium">{tp.name}</p>
                        <p className="text-xs text-muted-foreground" dir="ltr">
                          {tp.task_key}
                        </p>
                      </TableCell>
                      <TableCell>
                        <StatusBadge tone="primary">
                          {CAPABILITY_LABELS[tp.required_capability] ?? tp.required_capability}
                        </StatusBadge>
                      </TableCell>
                      <TableCell>
                        <Select
                          dir="rtl"
                          disabled={!isLive}
                          value={tp.routing_preference}
                          onValueChange={(v) =>
                            void handlePreferenceChange(
                              tp,
                              v as AiTaskProfileDto["routing_preference"],
                            )
                          }
                        >
                          <SelectTrigger className="h-8 w-36 bg-card">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="quality_first">کیفیت اول</SelectItem>
                            <SelectItem value="cost_first">هزینه اول</SelectItem>
                            <SelectItem value="latency_first">سرعت اول</SelectItem>
                            <SelectItem value="balanced">متعادل</SelectItem>
                          </SelectContent>
                        </Select>
                      </TableCell>
                      <TableCell className="tabular-nums">
                        {faNumber(Math.round(tp.confidence_threshold * 100))}٪
                      </TableCell>
                      <TableCell className="text-xs">
                        <div className="flex items-start justify-between gap-2">
                          <div className="space-y-0.5">
                            <p>
                              اصلی: {defProv?.name ?? "—"}{" "}
                              {defModel ? (
                                <span className="font-mono text-[11px]" dir="ltr">
                                  ({defModel.model_key})
                                </span>
                              ) : null}
                            </p>
                            <p className="text-muted-foreground">
                              جایگزین: {fbProv?.name ?? "ندارد"}{" "}
                              {fbModel ? (
                                <span className="font-mono text-[11px]" dir="ltr">
                                  ({fbModel.model_key})
                                </span>
                              ) : null}{" "}
                              {fbRule && !fbRule.is_enabled ? "· غیرفعال" : ""}
                            </p>
                          </div>
                          {isLive && (
                            <div className="flex items-center gap-1.5">
                              <Button
                                size="sm"
                                variant="outline"
                                className="h-7 px-2 text-xs"
                                disabled={testingRoutingId === tp.id}
                                onClick={() => void handleTestRouting(tp)}
                              >
                                <RefreshCw className="size-3.5" />
                                {testingRoutingId === tp.id ? "در حال تست…" : "تست مسیریابی"}
                              </Button>
                              <Button
                                size="sm"
                                variant="outline"
                                className="h-7 px-2 text-xs"
                                onClick={() => setEditingProfile(tp)}
                              >
                                <Settings2 className="size-3.5" /> تنظیم مدل
                              </Button>
                            </div>
                          )}
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </SectionCard>
        </TabsContent>

        <TabsContent value="usage" className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <SectionCard title="درخواست‌ها (۳۰ روز)" actions={<Activity className="size-4" />}>
              <p className="text-2xl font-bold">{faNumber(usage.total_requests)}</p>
            </SectionCard>
            <SectionCard title="توکن ورودی / خروجی" actions={<Cpu className="size-4" />}>
              <p className="text-lg font-bold tabular-nums">
                {faNumber(usage.total_input_tokens)} / {faNumber(usage.total_output_tokens)}
              </p>
            </SectionCard>
            <SectionCard title="هزینه اندازه‌گیری‌شده" actions={<ShieldCheck className="size-4" />}>
              <p className="text-2xl font-bold" dir="ltr">
                ${usage.measured_cost_usd.toFixed(4)}
              </p>
            </SectionCard>
            <SectionCard title="هزینه برآوردی" actions={<Zap className="size-4" />}>
              <p className="text-2xl font-bold" dir="ltr">
                ${usage.estimated_cost_usd.toFixed(4)}
              </p>
            </SectionCard>
          </div>

          <SectionCard title="لاگ‌های اخیر درخواست AI" bodyClassName="p-0">
            {logs.length === 0 ? (
              <p className="p-6 text-sm text-muted-foreground">هنوز درخواستی ثبت نشده است.</p>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Correlation ID</TableHead>
                    <TableHead>وظیفه</TableHead>
                    <TableHead>ارائه‌دهنده / مدل</TableHead>
                    <TableHead>وضعیت</TableHead>
                    <TableHead>زمان</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {logs.map((l) => (
                    <TableRow key={l.id}>
                      <TableCell dir="ltr" className="font-mono text-xs">
                        {l.correlation_id}
                      </TableCell>
                      <TableCell>{l.task_key}</TableCell>
                      <TableCell className="text-xs">
                        {l.provider_name} ({l.model_key}) {l.is_fallback ? "· Fallback" : ""}
                      </TableCell>
                      <TableCell>
                        <StatusBadge tone={l.status === "success" ? "success" : "danger"}>
                          {l.status}
                        </StatusBadge>
                      </TableCell>
                      <TableCell className="text-xs">{faDate(l.created_at)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </SectionCard>

          <SectionCard title="لاگ ممیزی تغییرات پیکربندی (Audit Log)" bodyClassName="p-0">
            {auditLogs.length === 0 ? (
              <p className="p-6 text-sm text-muted-foreground">هنوز تغییری ثبت نشده است.</p>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>رویداد</TableHead>
                    <TableHead>بخش</TableHead>
                    <TableHead>جزئیات</TableHead>
                    <TableHead>عامل</TableHead>
                    <TableHead>زمان</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {auditLogs.map((ev) => (
                    <TableRow key={ev.id}>
                      <TableCell className="font-mono text-xs" dir="ltr">
                        {String(ev.payload["action"] ?? ev.event_type)}
                      </TableCell>
                      <TableCell className="text-xs">{ev.aggregate_type}</TableCell>
                      <TableCell className="font-mono text-xs text-muted-foreground" dir="ltr">
                        {JSON.stringify(ev.payload)}
                      </TableCell>
                      <TableCell className="text-xs">{ev.actor}</TableCell>
                      <TableCell className="text-xs">{faDate(ev.occurred_at)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </SectionCard>
        </TabsContent>
      </Tabs>

      {(addingProvider || editingProvider) && (
        <ProviderDialog
          provider={editingProvider}
          onClose={() => {
            setAddingProvider(false);
            setEditingProvider(null);
          }}
          onSaved={async () => {
            await refresh();
            setAddingProvider(false);
            setEditingProvider(null);
          }}
        />
      )}

      {editingProfile && (
        <TaskRoutingDialog
          profile={editingProfile}
          providers={providers}
          onClose={() => setEditingProfile(null)}
          onSaved={async () => {
            await refresh();
            setEditingProfile(null);
          }}
        />
      )}

      {managingModels && (
        <ModelManagerDialog
          provider={managingModels.provider}
          autoDiscover={managingModels.autoDiscover}
          onClose={() => setManagingModels(null)}
          onRegistered={async () => {
            await refresh();
          }}
        />
      )}

      {editingModel && (
        <EditModelDialog
          provider={editingModel.provider}
          model={editingModel.model}
          onClose={() => setEditingModel(null)}
          onSaved={async () => {
            await refresh();
            setEditingModel(null);
          }}
        />
      )}
    </div>
  );
}

function ModelManagerDialog({
  provider,
  autoDiscover,
  onClose,
  onRegistered,
}: {
  provider: AiProviderDto;
  autoDiscover: boolean;
  onClose: () => void;
  onRegistered: () => Promise<void>;
}) {
  const supportsDiscovery = provider.vendor === "9router" || provider.vendor === "openai";
  const defaultCaps = provider.capabilities.includes("text_generation")
    ? ["text_generation"]
    : provider.capabilities.slice(0, 1);

  const [discovering, setDiscovering] = useState(false);
  const [discovered, setDiscovered] = useState<AiDiscoveredModelDto[]>([]);
  const [discoveryMsg, setDiscoveryMsg] = useState<string | null>(null);
  const [searchTerm, setSearchTerm] = useState("");
  const [modelKey, setModelKey] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [selectedCaps, setSelectedCaps] = useState<string[]>(defaultCaps);
  const [qualityTier, setQualityTier] = useState("3");
  const [inputCost, setInputCost] = useState("");
  const [outputCost, setOutputCost] = useState("");
  const [contextWindow, setContextWindow] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const runDiscovery = useCallback(async () => {
    setDiscovering(true);
    setError(null);
    setDiscoveryMsg(null);
    try {
      const res = await icpeClient.discoverAiProviderModels(provider.id);
      setDiscovered(res.models);
      setDiscoveryMsg(
        res.ok
          ? `${faNumber(res.models.length)} مدل از ${provider.name} کشف شد (${faNumber(res.latency_ms)}ms).`
          : res.message,
      );
      if (!res.ok) {
        setError(res.message);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "خطا در کشف مدل‌ها");
    } finally {
      setDiscovering(false);
    }
  }, [provider.id, provider.name]);

  useEffect(() => {
    if (autoDiscover && supportsDiscovery && provider.has_credentials) {
      void runDiscovery();
    }
  }, [autoDiscover, supportsDiscovery, provider.has_credentials, runDiscovery]);

  const toggleCap = (cap: string) => {
    setSelectedCaps((prev) =>
      prev.includes(cap) ? prev.filter((c) => c !== cap) : [...prev, cap],
    );
  };

  const handleSelectDiscovered = (item: AiDiscoveredModelDto) => {
    setModelKey(item.id);
    if (!displayName || discovered.some((d) => d.id === displayName)) {
      setDisplayName(item.id);
    }
    setError(null);
    setSuccessMsg(null);
  };

  const handleRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedKey = modelKey.trim();
    if (!trimmedKey) {
      setError("شناسه مدل (Model ID) الزامی است.");
      return;
    }
    if (selectedCaps.length === 0) {
      setError("حداقل یک قابلیت باید انتخاب شود.");
      return;
    }
    setSaving(true);
    setError(null);
    setSuccessMsg(null);
    try {
      const created = await icpeClient.registerAiModel({
        provider_id: provider.id,
        model_key: trimmedKey,
        display_name: displayName.trim() || trimmedKey,
        capabilities: selectedCaps,
        quality_tier: Number(qualityTier) || 3,
        ...(contextWindow.trim() ? { context_window: Number(contextWindow) } : {}),
        ...(inputCost.trim() ? { input_cost_per_1m: Number(inputCost) } : {}),
        ...(outputCost.trim() ? { output_cost_per_1m: Number(outputCost) } : {}),
      });
      setDiscovered((prev) =>
        prev.map((d) => (d.id === created.model_key ? { ...d, already_registered: true } : d)),
      );
      setSuccessMsg(`مدل «${created.model_key}» با موفقیت ثبت شد.`);
      setModelKey("");
      setDisplayName("");
      setInputCost("");
      setOutputCost("");
      setContextWindow("");
      await onRegistered();
    } catch (err) {
      setError(err instanceof Error ? err.message : "خطا در ثبت مدل");
    } finally {
      setSaving(false);
    }
  };

  const filteredDiscovered = discovered.filter((d) =>
    d.id.toLowerCase().includes(searchTerm.trim().toLowerCase()),
  );

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent dir="rtl" className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader className="text-start">
          <DialogTitle>مدیریت و کشف مدل‌ها — {provider.name}</DialogTitle>
          <DialogDescription>
            مدل‌های ارائه‌دهنده را کشف و انتخاب کنید یا شناسه دقیق مدل (Model ID) را به‌صورت دستی
            ثبت کنید.
          </DialogDescription>
        </DialogHeader>

        {supportsDiscovery && (
          <div className="space-y-3 rounded-lg border p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-medium">کشف خودکار مدل‌ها از {provider.vendor}</span>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={discovering || !provider.has_credentials}
                onClick={() => void runDiscovery()}
              >
                <Search className="size-3.5" />
                {discovering ? "در حال کشف…" : "کشف مدل‌ها"}
              </Button>
            </div>
            {discoveryMsg && <p className="text-xs text-muted-foreground">{discoveryMsg}</p>}
            {discovered.length > 0 && (
              <div className="space-y-2">
                <Input
                  dir="ltr"
                  value={searchTerm}
                  onChange={(e) => setSearchTerm(e.target.value)}
                  placeholder="Filter discovered model IDs (e.g. deepseek)..."
                  className="h-8 text-xs"
                />
                <div className="max-h-48 space-y-1 overflow-y-auto rounded-md border p-2">
                  {filteredDiscovered.map((item) => (
                    <div
                      key={item.id}
                      className="flex items-center justify-between gap-2 rounded px-2 py-1 text-xs hover:bg-muted/50"
                    >
                      <div className="min-w-0">
                        <span className="font-mono font-medium" dir="ltr">
                          {item.id}
                        </span>
                        {item.owned_by && (
                          <span className="ms-2 text-muted-foreground" dir="ltr">
                            ({item.owned_by})
                          </span>
                        )}
                      </div>
                      {item.already_registered ? (
                        <StatusBadge tone="success">ثبت‌شده</StatusBadge>
                      ) : (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-6 px-2 text-[11px]"
                          onClick={() => handleSelectDiscovered(item)}
                        >
                          انتخاب
                        </Button>
                      )}
                    </div>
                  ))}
                  {filteredDiscovered.length === 0 && (
                    <p className="py-2 text-center text-xs text-muted-foreground">
                      مدلی با این فیلتر یافت نشد.
                    </p>
                  )}
                </div>
              </div>
            )}
          </div>
        )}

        <form onSubmit={handleRegister} className="space-y-3 rounded-lg border p-3">
          <p className="text-xs font-medium">ثبت مدل (انتخاب‌شده یا دستی)</p>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <Label>Model ID (شناسه دقیق مدل)</Label>
              <Input
                dir="ltr"
                value={modelKey}
                onChange={(e) => setModelKey(e.target.value)}
                placeholder="deepseek-chat"
                required
              />
            </div>
            <div className="space-y-1">
              <Label>نام نمایشی (اختیاری)</Label>
              <Input
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
                placeholder="DeepSeek"
              />
            </div>
          </div>

          <div className="space-y-1.5">
            <Label>قابلیت‌های مدل</Label>
            <div className="flex flex-wrap gap-1.5">
              {provider.capabilities.map((cap) => {
                const active = selectedCaps.includes(cap);
                return (
                  <Button
                    key={cap}
                    type="button"
                    size="sm"
                    variant={active ? "default" : "outline"}
                    className="h-7 px-2.5 text-[11px]"
                    onClick={() => toggleCap(cap)}
                  >
                    {CAPABILITY_LABELS[cap] ?? cap}
                  </Button>
                );
              })}
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-4">
            <div className="space-y-1">
              <Label>سطح کیفیت (۱ تا ۵)</Label>
              <Select dir="rtl" value={qualityTier} onValueChange={setQualityTier}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {["5", "4", "3", "2", "1"].map((t) => (
                    <SelectItem key={t} value={t}>
                      {faNumber(Number(t))}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label>هزینه ورودی ($ / 1M)</Label>
              <Input
                dir="ltr"
                type="number"
                step="0.001"
                min="0"
                value={inputCost}
                onChange={(e) => setInputCost(e.target.value)}
                placeholder="0.27"
              />
            </div>
            <div className="space-y-1">
              <Label>هزینه خروجی ($ / 1M)</Label>
              <Input
                dir="ltr"
                type="number"
                step="0.001"
                min="0"
                value={outputCost}
                onChange={(e) => setOutputCost(e.target.value)}
                placeholder="1.10"
              />
            </div>
            <div className="space-y-1">
              <Label>Context Window</Label>
              <Input
                dir="ltr"
                type="number"
                min="1"
                value={contextWindow}
                onChange={(e) => setContextWindow(e.target.value)}
                placeholder="128000"
              />
            </div>
          </div>

          {error && <p className="text-xs text-destructive">{error}</p>}
          {successMsg && <p className="text-xs text-emerald-600">{successMsg}</p>}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              بستن
            </Button>
            <Button type="submit" disabled={saving}>
              {saving ? "در حال ثبت…" : "ثبت مدل"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function EditModelDialog({
  provider,
  model,
  onClose,
  onSaved,
}: {
  provider: AiProviderDto;
  model: AiModelDto;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const [displayName, setDisplayName] = useState(model.display_name);
  const [selectedCaps, setSelectedCaps] = useState<string[]>(model.capabilities);
  const [qualityTier, setQualityTier] = useState(String(model.quality_tier));
  const [inputCost, setInputCost] = useState(
    model.input_cost_per_1m !== null ? String(model.input_cost_per_1m) : "",
  );
  const [outputCost, setOutputCost] = useState(
    model.output_cost_per_1m !== null ? String(model.output_cost_per_1m) : "",
  );
  const [contextWindow, setContextWindow] = useState(
    model.context_window !== null ? String(model.context_window) : "",
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const toggleCap = (cap: string) => {
    setSelectedCaps((prev) =>
      prev.includes(cap) ? prev.filter((c) => c !== cap) : [...prev, cap],
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (selectedCaps.length === 0) {
      setError("حداقل یک قابلیت باید انتخاب شود.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await icpeClient.updateAiModel(model.id, {
        display_name: displayName.trim() || model.model_key,
        capabilities: selectedCaps,
        quality_tier: Number(qualityTier) || model.quality_tier,
        input_cost_per_1m: inputCost.trim() ? Number(inputCost) : null,
        output_cost_per_1m: outputCost.trim() ? Number(outputCost) : null,
        context_window: contextWindow.trim() ? Number(contextWindow) : null,
      });
      await onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "خطا در ویرایش مدل");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent dir="rtl" className="sm:max-w-xl">
        <DialogHeader className="text-start">
          <DialogTitle>ویرایش مدل — {model.model_key}</DialogTitle>
          <DialogDescription>
            شناسه مدل (<span dir="ltr">{model.model_key}</span>) ثابت می‌ماند؛ نام نمایشی،
            قابلیت‌ها، کیفیت و تعرفه قابل ویرایش است.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-3">
          <div className="space-y-1">
            <Label>نام نمایشی</Label>
            <Input value={displayName} onChange={(e) => setDisplayName(e.target.value)} required />
          </div>
          <div className="space-y-1.5">
            <Label>قابلیت‌های مدل</Label>
            <div className="flex flex-wrap gap-1.5">
              {provider.capabilities.map((cap) => {
                const active = selectedCaps.includes(cap);
                return (
                  <Button
                    key={cap}
                    type="button"
                    size="sm"
                    variant={active ? "default" : "outline"}
                    className="h-7 px-2.5 text-[11px]"
                    onClick={() => toggleCap(cap)}
                  >
                    {CAPABILITY_LABELS[cap] ?? cap}
                  </Button>
                );
              })}
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-4">
            <div className="space-y-1">
              <Label>کیفیت (۱ تا ۵)</Label>
              <Select dir="rtl" value={qualityTier} onValueChange={setQualityTier}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {["5", "4", "3", "2", "1"].map((t) => (
                    <SelectItem key={t} value={t}>
                      {faNumber(Number(t))}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label>ورودی ($ / 1M)</Label>
              <Input
                dir="ltr"
                type="number"
                step="0.001"
                min="0"
                value={inputCost}
                onChange={(e) => setInputCost(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>خروجی ($ / 1M)</Label>
              <Input
                dir="ltr"
                type="number"
                step="0.001"
                min="0"
                value={outputCost}
                onChange={(e) => setOutputCost(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Context Window</Label>
              <Input
                dir="ltr"
                type="number"
                min="1"
                value={contextWindow}
                onChange={(e) => setContextWindow(e.target.value)}
              />
            </div>
          </div>
          {error && <p className="text-xs text-destructive">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              انصراف
            </Button>
            <Button type="submit" disabled={saving}>
              {saving ? "در حال ذخیره…" : "ذخیره تغییرات"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ProviderDialog({
  provider,
  onClose,
  onSaved,
}: {
  provider: AiProviderDto | null;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const [vendor, setVendor] = useState(provider?.vendor ?? "jev");
  const [name, setName] = useState(provider?.name ?? "");
  const [baseUrl, setBaseUrl] = useState(provider?.base_url ?? "https://api.typesafe.ai/v1");
  const [apiKey, setApiKey] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      if (provider) {
        await icpeClient.updateAiProvider(provider.id, {
          name,
          base_url: baseUrl,
          ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
        });
      } else {
        await icpeClient.createAiProvider({
          vendor,
          name,
          base_url: baseUrl,
          ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
          is_enabled: Boolean(apiKey.trim()),
        });
      }
      setApiKey("");
      await onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "خطا در ذخیره ارائه‌دهنده");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent dir="rtl">
        <DialogHeader className="text-start">
          <DialogTitle>
            {provider ? `ویرایش ${provider.name}` : "افزودن ارائه‌دهنده AI"}
          </DialogTitle>
          <DialogDescription>
            کلید API به‌صورت رمزنگاری‌شده در سرور نگهداری می‌شود و هرگز به مرورگر برگردانده نمی‌شود.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-3">
          {!provider && (
            <div className="space-y-1">
              <Label>نوع سرویس‌دهنده</Label>
              <Select dir="rtl" value={vendor} onValueChange={setVendor}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="jev">TypeSafe Jev (Decision Intelligence)</SelectItem>
                  <SelectItem value="9router">9Router Gateway</SelectItem>
                  <SelectItem value="openai">OpenAI Direct</SelectItem>
                  <SelectItem value="anthropic">Anthropic (Prepared Stub)</SelectItem>
                  <SelectItem value="google">Google AI (Prepared Stub)</SelectItem>
                </SelectContent>
              </Select>
            </div>
          )}
          <div className="space-y-1">
            <Label>نام نمایشی</Label>
            <Input value={name} onChange={(e) => setName(e.target.value)} required />
          </div>
          <div className="space-y-1">
            <Label>Base URL</Label>
            <Input dir="ltr" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} />
          </div>
          <div className="space-y-1">
            <Label>API Key {provider ? "(برای تغییر وارد کنید)" : ""}</Label>
            <Input
              dir="ltr"
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="sk-..."
            />
          </div>
          {error && <p className="text-xs text-destructive">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              انصراف
            </Button>
            <Button type="submit" disabled={saving}>
              {saving ? "در حال ذخیره…" : "ذخیره"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function TaskRoutingDialog({
  profile,
  providers,
  onClose,
  onSaved,
}: {
  profile: AiTaskProfileDto;
  providers: AiProviderDto[];
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const defRule = profile.routing_rules[0];
  const fbRule = profile.fallback_rules[0];

  const [primaryProvId, setPrimaryProvId] = useState(
    defRule?.provider_id ?? providers[0]?.id ?? "",
  );
  const [primaryModelId, setPrimaryModelId] = useState(
    defRule?.model_id ?? providers.find((p) => p.id === defRule?.provider_id)?.models[0]?.id ?? "",
  );
  const [fallbackEnabled, setFallbackEnabled] = useState(fbRule?.is_enabled ?? false);
  const [fallbackProvId, setFallbackProvId] = useState(
    fbRule?.fallback_provider_id ?? providers[0]?.id ?? "",
  );
  const [fallbackModelId, setFallbackModelId] = useState(
    fbRule?.fallback_model_id ??
      providers.find((p) => p.id === fbRule?.fallback_provider_id)?.models[0]?.id ??
      "",
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isCompatibleModel = (m: AiModelDto) =>
    m.is_enabled && m.capabilities.includes(profile.required_capability);

  const primaryModels = (providers.find((p) => p.id === primaryProvId)?.models ?? []).filter(
    isCompatibleModel,
  );
  const fallbackModels = (providers.find((p) => p.id === fallbackProvId)?.models ?? []).filter(
    isCompatibleModel,
  );

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      await icpeClient.updateAiTaskProfile(profile.id, {
        primary_provider_id: primaryProvId,
        primary_model_id: primaryModelId || null,
        fallback_enabled: fallbackEnabled,
        ...(fallbackEnabled && fallbackProvId
          ? {
              fallback_provider_id: fallbackProvId,
              fallback_model_id: fallbackModelId || null,
            }
          : {}),
      });
      await onSaved();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "خطا در ذخیره مسیریابی؛ سازگاری قابلیت را بررسی کنید",
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent dir="rtl">
        <DialogHeader className="text-start">
          <DialogTitle>تنظیم مدل و Fallback — {profile.name}</DialogTitle>
          <DialogDescription>
            قابلیت الزامی:{" "}
            <span className="font-medium">
              {CAPABILITY_LABELS[profile.required_capability] ?? profile.required_capability}
            </span>
            . مدل یا ارائه‌دهنده ناسازگار توسط سرور رد می‌شود.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <Label>ارائه‌دهنده اصلی</Label>
            <Select
              dir="rtl"
              value={primaryProvId}
              onValueChange={(pid) => {
                setPrimaryProvId(pid);
                const firstM =
                  (providers.find((p) => p.id === pid)?.models ?? []).find(isCompatibleModel)?.id ??
                  "";
                setPrimaryModelId(firstM);
              }}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {providers.map((p) => (
                  <SelectItem key={p.id} value={p.id}>
                    {p.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-1.5">
            <Label>مدل اصلی</Label>
            <Select dir="rtl" value={primaryModelId} onValueChange={setPrimaryModelId}>
              <SelectTrigger>
                <SelectValue placeholder="انتخاب مدل…" />
              </SelectTrigger>
              <SelectContent>
                {primaryModels.map((m) => (
                  <SelectItem key={m.id} value={m.id}>
                    {m.model_key}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="flex items-center justify-between rounded-lg border p-3">
            <div>
              <p className="text-sm font-medium">فعال‌سازی Fallback</p>
              <p className="text-xs text-muted-foreground">
                در صورت خطای مدل اصلی، درخواست به مدل جایگزین هدایت شود.
              </p>
            </div>
            <Switch
              checked={fallbackEnabled}
              onCheckedChange={setFallbackEnabled}
              aria-label="فعال‌سازی Fallback"
            />
          </div>

          {fallbackEnabled && (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label>ارائه‌دهنده جایگزین</Label>
                <Select
                  dir="rtl"
                  value={fallbackProvId}
                  onValueChange={(pid) => {
                    setFallbackProvId(pid);
                    const firstM =
                      (providers.find((p) => p.id === pid)?.models ?? []).find(isCompatibleModel)
                        ?.id ?? "";
                    setFallbackModelId(firstM);
                  }}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {providers.map((p) => (
                      <SelectItem key={p.id} value={p.id}>
                        {p.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-1.5">
                <Label>مدل جایگزین</Label>
                <Select dir="rtl" value={fallbackModelId} onValueChange={setFallbackModelId}>
                  <SelectTrigger>
                    <SelectValue placeholder="انتخاب مدل…" />
                  </SelectTrigger>
                  <SelectContent>
                    {fallbackModels.map((m) => (
                      <SelectItem key={m.id} value={m.id}>
                        {m.model_key}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
          )}

          {error && <p className="text-xs text-destructive">{error}</p>}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              انصراف
            </Button>
            <Button type="submit" disabled={saving}>
              {saving ? "در حال ذخیره…" : "ذخیره پیکربندی"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
