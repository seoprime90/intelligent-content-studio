import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Cpu, Plus, RefreshCw, ShieldCheck, Zap } from "lucide-react";
import { useHydrated } from "@/hooks/use-hydrated";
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
import { icpeClient, type AiProviderDto, type AiTaskProfileDto } from "@/lib/api/icpeClient";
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
  const queryClient = useQueryClient();
  const healthQ = useQuery({
    queryKey: ["icpe", "health"],
    queryFn: () => icpeClient.health(),
    enabled: hydrated,
    retry: false,
    staleTime: 20_000,
  });
  const isLive = hydrated && healthQ.isSuccess && healthQ.data?.database === "ok";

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

  const providers = isLive ? (providersQ.data ?? []) : DEMO_AI_PROVIDERS;
  const profiles = isLive ? (profilesQ.data ?? []) : DEMO_AI_TASK_PROFILES;
  const usage = isLive ? (usageQ.data ?? DEMO_AI_USAGE) : DEMO_AI_USAGE;
  const logs = isLive ? (logsQ.data ?? []) : [];

  const [addingProvider, setAddingProvider] = useState(false);
  const [editingProvider, setEditingProvider] = useState<AiProviderDto | null>(null);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [testFeedback, setTestFeedback] = useState<string | null>(null);

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ["icpe", "ai"] });
  };

  const handleToggleProvider = async (p: AiProviderDto, next: boolean) => {
    if (!isLive) return;
    await icpeClient.updateAiProvider(p.id, { is_enabled: next });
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
          ) : (
            <DemoBadge label="پیش‌نمایش نمایشی — بک‌اند متصل نیست" />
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
                    <div className="flex items-center gap-2">
                      {isLive && (
                        <>
                          <Button size="sm" variant="outline" onClick={() => setEditingProvider(p)}>
                            ویرایش / کلید API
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
                      <ul className="space-y-1.5 text-xs">
                        {p.models.map((m) => (
                          <li key={m.id} className="flex items-center justify-between gap-2">
                            <span className="font-medium" dir="ltr">
                              {m.model_key}
                            </span>
                            <span className="text-muted-foreground">
                              کیفیت: {faNumber(m.quality_tier)}/۵
                              {m.avg_latency_ms ? ` · ${faNumber(m.avg_latency_ms)}ms` : ""}
                            </span>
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

        <TabsContent value="routing">
          <SectionCard
            title="پروفایل‌های وظیفه و قوانین مسیریابی"
            description="هر وظیفه فقط به ارائه‌دهنده‌ای با قابلیت سازگار مسیریابی می‌شود."
            actions={isLive ? undefined : <DemoBadge />}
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
                  const fbProv = providers.find((p) => p.id === fbRule?.fallback_provider_id);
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
                        <p>اصلی: {defProv?.name ?? "—"}</p>
                        <p className="text-muted-foreground">جایگزین: {fbProv?.name ?? "ندارد"}</p>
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
    </div>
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
