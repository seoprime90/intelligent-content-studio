import { useEffect, useId, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  FileImage,
  Loader2,
  RefreshCw,
  UploadCloud,
} from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { IcpeApiError, icpeClient, type MediaAssetDto } from "@/lib/api/icpeClient";
import { mediaKeys } from "./mediaKeys";
import {
  MEDIA_ALLOWED_MIME_TYPES,
  MEDIA_CATEGORIES,
  MEDIA_MAX_UPLOAD_BYTES,
  formatBytesFa,
  formatMediaError,
} from "./mediaLabels";

const MAX_PROCESS_POLLS = 60;

async function computeFileSha256Hex(file: File): Promise<string | null> {
  if (typeof globalThis.crypto === "undefined" || !globalThis.crypto.subtle) {
    return null;
  }
  try {
    const buffer =
      typeof file.arrayBuffer === "function"
        ? await file.arrayBuffer()
        : await new Response(file).arrayBuffer();
    const hashBuffer = await globalThis.crypto.subtle.digest("SHA-256", buffer);
    return Array.from(new Uint8Array(hashBuffer))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
  } catch {
    return null;
  }
}

interface MediaUploadDropzoneProps {
  siteId?: string | undefined;
  onUploaded?: ((asset: MediaAssetDto) => void) | undefined;
}

export function MediaUploadDropzone({ siteId, onUploaded }: MediaUploadDropzoneProps) {
  const inputId = useId();
  const queryClient = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [altText, setAltText] = useState("");
  const [caption, setCaption] = useState("");
  const [category, setCategory] = useState("general");

  const [isDragging, setIsDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [clientError, setClientError] = useState<string | null>(null);
  const [ambiguousError, setAmbiguousError] = useState<string | null>(null);
  const [recoveredAsset, setRecoveredAsset] = useState<MediaAssetDto | null>(null);
  const [activeAsset, setActiveAsset] = useState<MediaAssetDto | null>(null);
  const [pollCount, setPollCount] = useState(0);

  const shouldPoll =
    activeAsset !== null &&
    (activeAsset.status === "uploading" || activeAsset.status === "processing") &&
    pollCount < MAX_PROCESS_POLLS;

  const pollQuery = useQuery({
    queryKey: activeAsset ? mediaKeys.detail(activeAsset.id) : ["icpe", "media", "idle"],
    enabled: shouldPoll,
    queryFn: async () => {
      setPollCount((c) => c + 1);
      return icpeClient.getMediaAsset(activeAsset!.id);
    },
    refetchInterval: shouldPoll ? 2000 : false,
  });

  useEffect(() => {
    const latest = pollQuery.data;
    if (!latest) return;
    setActiveAsset(latest);
    if (latest.status === "ready" || latest.status === "failed") {
      void queryClient.invalidateQueries({ queryKey: mediaKeys.lists() });
      if (latest.status === "ready") {
        onUploaded?.(latest);
      }
    }
  }, [pollQuery.data, queryClient, onUploaded]);

  const validateAndSelectFile = (file: File | null) => {
    setClientError(null);
    setAmbiguousError(null);
    setRecoveredAsset(null);
    setActiveAsset(null);
    setPollCount(0);
    setProgress(0);

    if (!file) {
      setSelectedFile(null);
      return;
    }

    const mime = file.type.toLowerCase();
    const lowerName = file.name.toLowerCase();
    const isSvgOrGif =
      mime === "image/svg+xml" ||
      mime === "image/gif" ||
      lowerName.endsWith(".svg") ||
      lowerName.endsWith(".gif");

    if (isSvgOrGif || (mime && !MEDIA_ALLOWED_MIME_TYPES.has(mime))) {
      setSelectedFile(null);
      setClientError(
        "فقط فایل‌های JPEG، PNG و WebP مجاز هستند (فرمت‌های SVG و GIF پشتیبانی نمی‌شوند).",
      );
      return;
    }

    if (file.size <= 0) {
      setSelectedFile(null);
      setClientError("فایل انتخاب‌شده خالی است.");
      return;
    }

    if (file.size > MEDIA_MAX_UPLOAD_BYTES) {
      setSelectedFile(null);
      setClientError(`حجم فایل (${formatBytesFa(file.size)}) از سقف مجاز ۱۰ مگابایت بیشتر است.`);
      return;
    }

    setSelectedFile(file);
  };

  const executeUpload = async () => {
    if (!selectedFile || uploading) return;
    setUploading(true);
    setProgress(0);
    setClientError(null);
    setAmbiguousError(null);
    setRecoveredAsset(null);
    setPollCount(0);

    try {
      const created = await icpeClient.uploadMediaAsset({
        file: selectedFile,
        siteId,
        title: title.trim() || undefined,
        altText: altText.trim() || undefined,
        caption: caption.trim() || undefined,
        category,
        onProgress: (pct) => setProgress(pct),
      });

      setActiveAsset(created);
      await queryClient.invalidateQueries({ queryKey: mediaKeys.lists() });
      if (created.status === "ready") {
        onUploaded?.(created);
      }
      setSelectedFile(null);
      setTitle("");
      setAltText("");
      setCaption("");
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    } catch (err) {
      const isDeterministic =
        err instanceof IcpeApiError &&
        (err.status === 401 ||
          err.status === 403 ||
          err.status === 409 ||
          err.status === 413 ||
          err.status === 422);

      if (isDeterministic) {
        setClientError(formatMediaError(err));
      } else {
        // Ambiguous outcome (network / timeout / 5xx): never blindly auto-reupload.
        // Query by filename strictly as a hint and verify identity via SHA-256 only.
        const errMsg = formatMediaError(err);
        try {
          const [localSha256, hint] = await Promise.all([
            computeFileSha256Hex(selectedFile),
            icpeClient.listMediaAssets({
              q: selectedFile.name,
              limit: 10,
              offset: 0,
            }),
          ]);
          const verifiedMatch = localSha256
            ? hint.items.find((item) => item.sha256_original === localSha256)
            : undefined;
          if (verifiedMatch) {
            setRecoveredAsset(verifiedMatch);
            setActiveAsset(verifiedMatch);
            await queryClient.invalidateQueries({ queryKey: mediaKeys.lists() });
            return;
          }
        } catch {
          // ignore hint lookup failure
        }
        setAmbiguousError(
          `${errMsg} نتیجه نهایی بارگذاری در سرور نامشخص است؛ جستجوی نام فایل صرفاً یک بررسی کمکی است و نبود نتیجه یا تطابق نداشتن SHA-256 به‌معنای تأیید یا رد قطعی نیست. در صورت نیاز می‌توانید به‌صورت دستی ارسال مجدد را انجام دهید (سرور از ثبت تکراری بر اساس SHA-256 جلوگیری می‌کند).`,
        );
      }
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="space-y-4 rounded-xl border bg-card p-4">
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setIsDragging(true);
        }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setIsDragging(false);
          validateAndSelectFile(e.dataTransfer.files.item(0));
        }}
        className={`rounded-lg border-2 border-dashed p-6 text-center transition-colors ${
          isDragging ? "border-primary bg-primary/5" : "border-muted-foreground/25"
        }`}
      >
        <input
          ref={fileInputRef}
          id={inputId}
          type="file"
          accept="image/jpeg,image/png,image/webp"
          className="sr-only"
          aria-label="انتخاب فایل تصویر برای بارگذاری"
          onChange={(e) => validateAndSelectFile(e.target.files?.[0] ?? null)}
        />
        <label
          htmlFor={inputId}
          className="flex cursor-pointer flex-col items-center gap-2 focus-within:outline-none"
        >
          <UploadCloud className="size-8 text-muted-foreground" aria-hidden="true" />
          <span className="text-sm font-medium">
            فایل تصویر را اینجا بکشید یا برای انتخاب کلیک کنید
          </span>
          <span className="text-xs text-muted-foreground">
            فرمت‌های مجاز: JPEG، PNG، WebP • حداکثر حجم: ۱۰ مگابایت
          </span>
        </label>

        {selectedFile && (
          <div className="mt-3 inline-flex items-center gap-2 rounded-md bg-muted px-3 py-1.5 text-xs">
            <FileImage className="size-4 text-primary" aria-hidden="true" />
            <span dir="ltr">{selectedFile.name}</span>
            <span className="text-muted-foreground">({formatBytesFa(selectedFile.size)})</span>
          </div>
        )}
      </div>

      {selectedFile && (
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="upload-title">عنوان تصویر (فارسی)</Label>
            <Input
              id="upload-title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="مثال: نمودار سئو تکنیکال"
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="upload-category">دسته‌بندی</Label>
            <Select value={category} onValueChange={setCategory}>
              <SelectTrigger id="upload-category">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {MEDIA_CATEGORIES.map((c) => (
                  <SelectItem key={c.value} value={c.value}>
                    {c.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1.5 sm:col-span-2">
            <Label htmlFor="upload-alt">متن جایگزین (Alt Text فارسی)</Label>
            <Input
              id="upload-alt"
              value={altText}
              onChange={(e) => setAltText(e.target.value)}
              placeholder="توضیح دقیق تصویر برای دسترس‌پذیری و سئو…"
            />
          </div>
          <div className="space-y-1.5 sm:col-span-2">
            <Label htmlFor="upload-caption">کپشن (توضیح زیر تصویر)</Label>
            <Textarea
              id="upload-caption"
              rows={2}
              value={caption}
              onChange={(e) => setCaption(e.target.value)}
              placeholder="توضیح اختیاری زیر تصویر…"
            />
          </div>
          <div className="flex items-center gap-2 sm:col-span-2">
            <Button type="button" disabled={uploading} onClick={() => void executeUpload()}>
              {uploading ? (
                <>
                  <Loader2 className="size-4 animate-spin" />
                  در حال بارگذاری…
                </>
              ) : (
                "شروع بارگذاری"
              )}
            </Button>
            <Button
              type="button"
              variant="ghost"
              disabled={uploading}
              onClick={() => validateAndSelectFile(null)}
            >
              انصراف
            </Button>
          </div>
        </div>
      )}

      {uploading && (
        <div className="space-y-1.5" aria-live="polite">
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span>در حال ارسال فایل به سرور…</span>
            <span>{progress}%</span>
          </div>
          <Progress value={progress} aria-label="پیشرفت بارگذاری" />
        </div>
      )}

      {clientError && (
        <Alert variant="destructive" aria-live="polite">
          <AlertTriangle className="size-4" />
          <AlertTitle>خطای بارگذاری</AlertTitle>
          <AlertDescription>{clientError}</AlertDescription>
        </Alert>
      )}

      {ambiguousError && (
        <Alert variant="destructive" aria-live="polite">
          <AlertTriangle className="size-4" />
          <AlertTitle>وضعیت بارگذاری نامشخص</AlertTitle>
          <AlertDescription className="space-y-2">
            <p>{ambiguousError}</p>
            {selectedFile && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={uploading}
                onClick={() => void executeUpload()}
              >
                <RefreshCw className="size-3.5" />
                بررسی و ارسال مجدد
              </Button>
            )}
          </AlertDescription>
        </Alert>
      )}

      {recoveredAsset && (
        <Alert aria-live="polite">
          <CheckCircle2 className="size-4" />
          <AlertTitle>تصویر قبلاً ثبت شده بود</AlertTitle>
          <AlertDescription>
            این فایل پیش‌تر در سرور ثبت شده و از رکورد موجود بازیابی شد.
          </AlertDescription>
        </Alert>
      )}

      {activeAsset && !recoveredAsset && (
        <Alert aria-live="polite">
          <CheckCircle2 className="size-4" />
          <AlertTitle>
            {activeAsset.deduplicated
              ? "فایل تکراری بود؛ از نسخه موجود استفاده شد"
              : activeAsset.status === "ready"
                ? "تصویر با موفقیت پردازش و آماده شد"
                : activeAsset.status === "failed"
                  ? "پردازش تصویر با خطا مواجه شد"
                  : "فایل دریافت شد و در حال پردازش است…"}
          </AlertTitle>
          <AlertDescription className="space-y-2">
            {activeAsset.status === "failed" && activeAsset.error_message && (
              <p className="text-destructive">{activeAsset.error_message}</p>
            )}
            {(activeAsset.status === "uploading" || activeAsset.status === "processing") &&
              pollCount >= MAX_PROCESS_POLLS && (
                <div className="flex items-center gap-2">
                  <span>پردازش بیش از حد معمول زمان برد.</span>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setPollCount(0);
                      void pollQuery.refetch();
                    }}
                  >
                    بررسی مجدد وضعیت
                  </Button>
                </div>
              )}
          </AlertDescription>
        </Alert>
      )}
    </div>
  );
}
