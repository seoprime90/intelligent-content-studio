import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, Save, Trash2 } from "lucide-react";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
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
import { Textarea } from "@/components/ui/textarea";
import { icpeClient, type MediaAssetDto } from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";
import { MediaDeleteDialog } from "./MediaDeleteDialog";
import { WordPressMediaSyncSection } from "./WordPressMediaSyncSection";
import { mediaKeys } from "./mediaKeys";
import {
  MEDIA_CATEGORIES,
  MEDIA_STATUS_META,
  USAGE_COUNT_LABEL,
  formatBytesFa,
  formatMediaError,
} from "./mediaLabels";

interface MediaAssetDetailSheetProps {
  assetId: string | null;
  siteId: string | null;
  canEdit: boolean;
  onClose: () => void;
}

export function MediaAssetDetailSheet({
  assetId,
  siteId,
  canEdit,
  onClose,
}: MediaAssetDetailSheetProps) {
  const queryClient = useQueryClient();

  const detailQuery = useQuery({
    queryKey: assetId ? mediaKeys.detail(assetId) : ["icpe", "media", "detail", "none"],
    enabled: assetId !== null,
    staleTime: 60_000,
    queryFn: () => icpeClient.getMediaAsset(assetId!),
  });

  const asset: MediaAssetDto | null = detailQuery.data ?? null;

  const [title, setTitle] = useState("");
  const [altText, setAltText] = useState("");
  const [caption, setCaption] = useState("");
  const [category, setCategory] = useState("general");
  const [tagsText, setTagsText] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveNotice, setSaveNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [previewRetried, setPreviewRetried] = useState(false);

  useEffect(() => {
    if (!asset) return;
    setTitle(asset.title);
    setAltText(asset.alt_text);
    setCaption(asset.caption);
    setCategory(asset.category || "general");
    setTagsText(asset.tags.join("، "));
    setSaveNotice(null);
    setPreviewRetried(false);
  }, [asset]);

  const handleSave = async () => {
    if (!asset || !canEdit || saving) return;
    setSaving(true);
    setSaveNotice(null);
    try {
      const tags = tagsText
        .split(/[،,]/)
        .map((t) => t.trim())
        .filter(Boolean);
      const updated = await icpeClient.updateMediaAsset(asset.id, {
        title: title.trim(),
        alt_text: altText.trim(),
        caption: caption.trim(),
        category,
        tags,
      });
      queryClient.setQueryData(mediaKeys.detail(asset.id), updated);
      await queryClient.invalidateQueries({ queryKey: mediaKeys.lists() });
      setSaveNotice({ ok: true, text: "اطلاعات تصویر ذخیره شد." });
    } catch (err) {
      setSaveNotice({ ok: false, text: formatMediaError(err) });
    } finally {
      setSaving(false);
    }
  };

  return (
    <Sheet open={assetId !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="left" className="w-full overflow-y-auto sm:max-w-xl">
        <SheetHeader>
          <SheetTitle>{asset?.title || asset?.original_filename || "جزئیات تصویر"}</SheetTitle>
          <SheetDescription>
            مشاهده پیش‌نمایش، ویرایش متادیتای فارسی و مدیریت همگام‌سازی وردپرس
          </SheetDescription>
        </SheetHeader>

        {detailQuery.isLoading && (
          <div className="flex items-center justify-center py-12 text-muted-foreground">
            <Loader2 className="size-6 animate-spin" />
          </div>
        )}

        {detailQuery.isError && (
          <p className="py-6 text-sm text-destructive">{formatMediaError(detailQuery.error)}</p>
        )}

        {asset && (
          <div className="mt-4 space-y-5">
            <div className="overflow-hidden rounded-lg border bg-muted/30">
              {asset.preview_url || asset.thumb_url ? (
                <img
                  src={asset.preview_url ?? asset.thumb_url ?? undefined}
                  alt={asset.alt_text || asset.title || asset.original_filename}
                  className="max-h-64 w-full object-contain"
                  onError={() => {
                    if (!previewRetried) {
                      setPreviewRetried(true);
                      void queryClient.invalidateQueries({
                        queryKey: mediaKeys.detail(asset.id),
                      });
                    }
                  }}
                />
              ) : (
                <div className="flex h-40 items-center justify-center text-xs text-muted-foreground">
                  پیش‌نمایش در دسترس نیست
                </div>
              )}
            </div>

            <div className="grid grid-cols-2 gap-2 rounded-lg border bg-muted/20 p-3 text-xs">
              <div>
                <span className="text-muted-foreground">وضعیت: </span>
                <StatusBadge tone={MEDIA_STATUS_META[asset.status].tone}>
                  {MEDIA_STATUS_META[asset.status].label}
                </StatusBadge>
              </div>
              <div>
                <span className="text-muted-foreground">ابعاد: </span>
                <span dir="ltr">
                  {asset.width > 0 ? `${asset.width} × ${asset.height}` : "نامشخص"}
                </span>
              </div>
              <div>
                <span className="text-muted-foreground">حجم اصلی: </span>
                <span>{formatBytesFa(asset.byte_size)}</span>
              </div>
              <div>
                <span className="text-muted-foreground">حجم نسخه‌های بهینه: </span>
                <span>{formatBytesFa(asset.derived_byte_size)}</span>
              </div>
              <div className="col-span-2">
                <span className="text-muted-foreground">{USAGE_COUNT_LABEL}: </span>
                <strong>{faNumber(asset.usage_count)}</strong>
                <span className="ms-1 text-[11px] text-muted-foreground">
                  (در نسخه‌های پیش‌نویس آخر، در انتظار تأیید و تأییدشده)
                </span>
              </div>
              <div className="col-span-2 text-muted-foreground">
                تاریخ ثبت: {faDate(asset.created_at)}
              </div>
            </div>

            <div className="space-y-3">
              <div className="space-y-1.5">
                <Label htmlFor="detail-title">عنوان</Label>
                <Input
                  id="detail-title"
                  value={title}
                  readOnly={!canEdit}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="detail-alt">متن جایگزین (Alt Text فارسی)</Label>
                <Input
                  id="detail-alt"
                  value={altText}
                  readOnly={!canEdit}
                  onChange={(e) => setAltText(e.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="detail-caption">کپشن</Label>
                <Textarea
                  id="detail-caption"
                  rows={2}
                  value={caption}
                  readOnly={!canEdit}
                  onChange={(e) => setCaption(e.target.value)}
                />
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <Label htmlFor="detail-category">دسته‌بندی</Label>
                  <Select value={category} onValueChange={setCategory} disabled={!canEdit}>
                    <SelectTrigger id="detail-category">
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
                <div className="space-y-1.5">
                  <Label htmlFor="detail-tags">برچسب‌ها (جداشده با ویرگول)</Label>
                  <Input
                    id="detail-tags"
                    value={tagsText}
                    readOnly={!canEdit}
                    onChange={(e) => setTagsText(e.target.value)}
                  />
                </div>
              </div>

              {canEdit && (
                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <Button type="button" disabled={saving} onClick={() => void handleSave()}>
                    {saving ? (
                      <Loader2 className="size-4 animate-spin" />
                    ) : (
                      <Save className="size-4" />
                    )}
                    ذخیره متادیتا
                  </Button>
                  <Button
                    type="button"
                    variant="destructive"
                    size="sm"
                    onClick={() => setDeleteOpen(true)}
                  >
                    <Trash2 className="size-4" />
                    حذف تصویر
                  </Button>
                </div>
              )}

              {saveNotice && (
                <p className={`text-xs ${saveNotice.ok ? "text-emerald-600" : "text-destructive"}`}>
                  {saveNotice.text}
                </p>
              )}
            </div>

            <WordPressMediaSyncSection asset={asset} siteId={siteId} canEdit={canEdit} />

            <MediaDeleteDialog
              asset={asset}
              open={deleteOpen}
              onOpenChange={setDeleteOpen}
              onDeleted={onClose}
            />
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}
