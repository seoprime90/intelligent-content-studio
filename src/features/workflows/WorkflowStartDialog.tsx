import { useEffect, useState } from "react";
import { AlertCircle, Play } from "lucide-react";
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
import type { WorkflowDefinitionDto, WorkflowRunStartRequestDto } from "@/types/workflows";

interface WorkflowStartDialogProps {
  definition: WorkflowDefinitionDto | null;
  sites: Array<{ id: string; label: string }>;
  isSubmitting: boolean;
  errorMessage: string | null;
  onClose: () => void;
  onStart: (body: WorkflowRunStartRequestDto) => Promise<void>;
}

function makeIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `wf-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export function WorkflowStartDialog({
  definition,
  sites,
  isSubmitting,
  errorMessage,
  onClose,
  onStart,
}: WorkflowStartDialogProps) {
  const [siteId, setSiteId] = useState("");
  const [projectId, setProjectId] = useState("");
  const [idempotencyKey, setIdempotencyKey] = useState("");

  useEffect(() => {
    if (definition) {
      setSiteId(sites[0]?.id ?? "");
      setProjectId("");
      setIdempotencyKey(makeIdempotencyKey());
    }
  }, [definition, sites]);

  if (!definition) {
    return null;
  }

  const canSubmit = Boolean(siteId.trim() && projectId.trim() && idempotencyKey.trim());

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!definition || !canSubmit) return;
    await onStart({
      definition_id: definition.id,
      version: definition.current_version,
      project_id: projectId.trim(),
      site_id: siteId.trim(),
      idempotency_key: idempotencyKey.trim(),
    });
  }

  return (
    <Dialog open={Boolean(definition)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md" dir="rtl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Play className="size-4 text-primary" aria-hidden />
            <span>شروع اجرای گردش‌کار</span>
          </DialogTitle>
          <DialogDescription>
            {definition.name} (نسخه {definition.current_version})
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="space-y-4">
          {errorMessage && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-danger-soft p-3 text-xs text-destructive"
            >
              <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
              <span>{errorMessage}</span>
            </div>
          )}

          <div className="space-y-2">
            <Label htmlFor="wf-start-site">سایت</Label>
            {sites.length > 0 ? (
              <Select value={siteId} onValueChange={setSiteId}>
                <SelectTrigger id="wf-start-site">
                  <SelectValue placeholder="انتخاب سایت" />
                </SelectTrigger>
                <SelectContent>
                  {sites.map((site) => (
                    <SelectItem key={site.id} value={site.id}>
                      {site.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            ) : (
              <Input
                id="wf-start-site"
                value={siteId}
                onChange={(e) => setSiteId(e.target.value)}
                placeholder="شناسه سایت (site_id)"
                dir="ltr"
              />
            )}
          </div>

          <div className="space-y-2">
            <Label htmlFor="wf-start-project">شناسه پروژه محتوا (project_id)</Label>
            <Input
              id="wf-start-project"
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
              placeholder="مثال: proj-..."
              dir="ltr"
              required
            />
          </div>

          <div className="space-y-2">
            <Label htmlFor="wf-start-idempotency">کلید یکتاسازی (Idempotency Key)</Label>
            <Input
              id="wf-start-idempotency"
              value={idempotencyKey}
              onChange={(e) => setIdempotencyKey(e.target.value)}
              dir="ltr"
              className="font-mono text-xs"
              required
            />
          </div>

          <DialogFooter className="gap-2 sm:justify-start">
            <Button type="submit" disabled={!canSubmit || isSubmitting}>
              {isSubmitting ? "در حال ثبت..." : "شروع اجرا"}
            </Button>
            <Button type="button" variant="outline" onClick={onClose} disabled={isSubmitting}>
              انصراف
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
