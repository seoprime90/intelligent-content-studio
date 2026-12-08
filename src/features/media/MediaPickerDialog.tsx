import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Check,
  ExternalLink,
  Image as ImageIcon,
  Loader2,
  Search,
  Upload,
} from "lucide-react";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAuth } from "@/features/auth/useAuth";
import {
  icpeClient,
  type ImageBlockDto,
  type MediaAssetDto,
  type WordPressMediaMappingDto,
} from "@/lib/api/icpeClient";
import { mediaKeys } from "./mediaKeys";
import { WP_MEDIA_SYNC_STATUS_META, formatMediaError } from "./mediaLabels";

interface MediaPickerDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  siteId: string;
  requireWordPressSynced?: boolean;
  initialValue?:
    | {
        mediaAssetId?: string | null | undefined;
        src?: string | undefined;
        alt?: string | undefined;
        caption?: string | undefined;
      }
    | undefined;
  onSelect: (block: ImageBlockDto) => void;
}

export function MediaPickerDialog({
  open,
  onOpenChange,
  siteId,
  requireWordPressSynced = false,
  initialValue,
  onSelect,
}: MediaPickerDialogProps) {
  const queryClient = useQueryClient();
  const { activeTenant } = useAuth();
  const role = activeTenant?.role ?? "viewer";
  const canEdit = role === "owner" || role === "admin" || role === "editor";

  const [tab, setTab] = useState<"library" | "external">(
    initialValue?.src && !initialValue?.mediaAssetId ? "external" : "library",
  );
  const [searchText, setSearchText] = useState("");
  const [selectedAsset, setSelectedAsset] = useState<MediaAssetDto | null>(null);
  const [altText, setAltText] = useState(initialValue?.alt ?? "");
  const [caption, setCaption] = useState(initialValue?.caption ?? "");
  const [externalSrc, setExternalSrc] = useState(initialValue?.src ?? "");
  const [externalError, setExternalError] = useState<string | null>(null);
  const [syncingAssetId, setSyncingAssetId] = useState<string | null>(null);
  const syncInFlightRef = useRef(false);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setTab(initialValue?.src && !initialValue?.mediaAssetId ? "external" : "library");
    setAltText(initialValue?.alt ?? "");
    setCaption(initialValue?.caption ?? "");
    setExternalSrc(initialValue?.src ?? "");
    setExternalError(null);
    setSyncNotice(null);
    setSelectedAsset(null);
  }, [open, initialValue]);

  const assetsQuery = useQuery({
    queryKey: mediaKeys.list({
      status: "ready",
      q: searchText.trim() || undefined,
      limit: 12,
      offset: 0,
    }),
    enabled: open,
    staleTime: 60_000,
    queryFn: () =>
      icpeClient.listMediaAssets({
        status: "ready",
        q: searchText.trim() || undefined,
        limit: 12,
        offset: 0,
      }),
  });

  const mappingsQuery = useQuery({
    queryKey: mediaKeys.wpMappings(siteId),
    enabled: open && Boolean(siteId),
    staleTime: 30_000,
    queryFn: () => icpeClient.listSiteWordPressMediaMappings(siteId),
  });

  const mappingsByAsset = useMemo(() => {
    const map = new Map<string, WordPressMediaMappingDto>();
    for (const m of mappingsQuery.data ?? []) {
      map.set(m.media_asset_id, m);
    }
    return map;
  }, [mappingsQuery.data]);

  const selectedMapping = selectedAsset ? (mappingsByAsset.get(selectedAsset.id) ?? null) : null;
  const isSelectedSynced = selectedMapping?.sync_status === "synced";

  const handleSyncSelected = async (assetId: string) => {
    if (!siteId || syncInFlightRef.current || syncingAssetId !== null) return;
    syncInFlightRef.current = true;
    setSyncingAssetId(assetId);
    setSyncNotice(null);
    try {
      await icpeClient.enqueueWordPressMediaUpload(siteId, assetId);
      setSyncNotice("درخواست همگام‌سازی تصویر با وردپرس ثبت شد.");
      await queryClient.invalidateQueries({ queryKey: mediaKeys.wpMappings(siteId) });
    } catch (err) {
      setSyncNotice(formatMediaError(err));
    } finally {
      syncInFlightRef.current = false;
      setSyncingAssetId(null);
    }
  };

  const handleConfirmLibrary = () => {
    if (!selectedAsset) return;
    if (requireWordPressSynced && !isSelectedSynced) return;
    onSelect({
      type: "core/image",
      media_asset_id: selectedAsset.id,
      src: "",
      alt: altText.trim() || selectedAsset.alt_text,
      caption: caption.trim() || selectedAsset.caption,
    });
    onOpenChange(false);
  };

  const handleConfirmExternal = () => {
    const cleaned = externalSrc.trim();
    if (!/^https?:\/\/\S+$/i.test(cleaned)) {
      setExternalError("آدرس تصویر باید یک لینک معتبر http:// یا https:// باشد.");
      return;
    }
    onSelect({
      type: "core/image",
      src: cleaned,
      media_asset_id: null,
      alt: altText.trim(),
      caption: caption.trim(),
    });
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>انتخاب تصویر برای مقاله</DialogTitle>
          <DialogDescription>
            می‌توانید تصویر آماده را از کتابخانه رسانه انتخاب کنید یا لینک تصویر خارجی وارد نمایید.
          </DialogDescription>
        </DialogHeader>

        <Tabs value={tab} onValueChange={(v) => setTab(v as "library" | "external")}>
          <TabsList className="grid w-full grid-cols-2">
            <TabsTrigger value="library">کتابخانه رسانه</TabsTrigger>
            <TabsTrigger value="external">لینک تصویر خارجی</TabsTrigger>
          </TabsList>

          <TabsContent value="library" className="space-y-4 pt-3">
            <div className="relative">
              <Search
                className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
                aria-hidden="true"
              />
              <Input
                value={searchText}
                onChange={(e) => setSearchText(e.target.value)}
                placeholder="جستجو در تصاویر آماده…"
                aria-label="جستجو در تصاویر آماده"
                className="ps-9"
              />
            </div>

            {assetsQuery.isLoading && (
              <div className="flex justify-center py-8 text-muted-foreground">
                <Loader2 className="size-5 animate-spin" />
              </div>
            )}

            {assetsQuery.isError && (
              <p className="text-xs text-destructive">{formatMediaError(assetsQuery.error)}</p>
            )}

            {!assetsQuery.isLoading && (assetsQuery.data?.items ?? []).length === 0 && (
              <p className="py-6 text-center text-xs text-muted-foreground">
                هیچ تصویر آماده‌ای یافت نشد.
              </p>
            )}

            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              {(assetsQuery.data?.items ?? []).map((asset) => {
                const mapping = mappingsByAsset.get(asset.id);
                const wpMeta = mapping ? WP_MEDIA_SYNC_STATUS_META[mapping.sync_status] : null;
                const isSelected = selectedAsset?.id === asset.id;
                const thumbSrc = asset.thumb_url ?? asset.preview_url;

                return (
                  <button
                    key={asset.id}
                    type="button"
                    onClick={() => {
                      setSelectedAsset(asset);
                      if (!altText.trim() && asset.alt_text) setAltText(asset.alt_text);
                      if (!caption.trim() && asset.caption) setCaption(asset.caption);
                    }}
                    className={`overflow-hidden rounded-lg border text-start transition-all ${
                      isSelected
                        ? "border-primary ring-2 ring-primary/30"
                        : "hover:border-primary/50"
                    }`}
                  >
                    <div className="relative flex h-24 w-full items-center justify-center bg-muted/40">
                      {thumbSrc ? (
                        <img
                          src={thumbSrc}
                          alt={asset.alt_text || asset.title || asset.original_filename}
                          className="h-full w-full object-cover"
                        />
                      ) : (
                        <ImageIcon className="size-6 text-muted-foreground" aria-hidden="true" />
                      )}
                      {isSelected && (
                        <span className="absolute end-1.5 top-1.5 rounded-full bg-primary p-1 text-primary-foreground">
                          <Check className="size-3" />
                        </span>
                      )}
                    </div>
                    <div className="space-y-1 p-2">
                      <p className="truncate text-xs font-medium">
                        {asset.title || asset.original_filename}
                      </p>
                      <StatusBadge tone={wpMeta ? wpMeta.tone : "neutral"}>
                        {wpMeta ? wpMeta.label : "همگام‌سازی نشده"}
                      </StatusBadge>
                    </div>
                  </button>
                );
              })}
            </div>

            {selectedAsset && !isSelectedSynced && (
              <Alert variant={requireWordPressSynced ? "destructive" : "default"}>
                <AlertTriangle className="size-4" />
                <AlertTitle>
                  {requireWordPressSynced
                    ? "تصویر با وردپرس همگام‌سازی نشده است"
                    : "یادآوری همگام‌سازی وردپرس"}
                </AlertTitle>
                <AlertDescription className="space-y-2 text-xs">
                  <p>
                    {requireWordPressSynced
                      ? "در این مرحله فقط تصاویر همگام‌سازی‌شده با سایت وردپرس قابل انتخاب هستند."
                      : "این تصویر هنوز به سایت وردپرس ارسال نشده است و پیش از انتشار نهایی باید همگام‌سازی شود."}
                  </p>
                  {canEdit && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={syncingAssetId !== null}
                      onClick={() => void handleSyncSelected(selectedAsset.id)}
                    >
                      {syncingAssetId === selectedAsset.id ? (
                        <Loader2 className="size-3.5 animate-spin" />
                      ) : (
                        <Upload className="size-3.5" />
                      )}
                      ارسال به وردپرس
                    </Button>
                  )}
                  {syncNotice && <p>{syncNotice}</p>}
                </AlertDescription>
              </Alert>
            )}

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label htmlFor="picker-alt">متن جایگزین (Alt)</Label>
                <Input
                  id="picker-alt"
                  value={altText}
                  onChange={(e) => setAltText(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="picker-caption">کپشن</Label>
                <Input
                  id="picker-caption"
                  value={caption}
                  onChange={(e) => setCaption(e.target.value)}
                />
              </div>
            </div>

            <div className="flex justify-end gap-2">
              <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
                انصراف
              </Button>
              <Button
                type="button"
                disabled={!selectedAsset || (requireWordPressSynced && !isSelectedSynced)}
                onClick={handleConfirmLibrary}
              >
                انتخاب تصویر
              </Button>
            </div>
          </TabsContent>

          <TabsContent value="external" className="space-y-4 pt-3">
            <div className="space-y-1.5">
              <Label htmlFor="picker-external-src">آدرس تصویر خارجی (HTTPS)</Label>
              <div className="relative">
                <ExternalLink
                  className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
                  aria-hidden="true"
                />
                <Input
                  id="picker-external-src"
                  dir="ltr"
                  value={externalSrc}
                  onChange={(e) => {
                    setExternalSrc(e.target.value);
                    setExternalError(null);
                  }}
                  placeholder="https://example.com/images/hero.webp"
                  className="ps-9"
                />
              </div>
              {externalError && <p className="text-xs text-destructive">{externalError}</p>}
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label htmlFor="picker-ext-alt">متن جایگزین (Alt)</Label>
                <Input
                  id="picker-ext-alt"
                  value={altText}
                  onChange={(e) => setAltText(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="picker-ext-caption">کپشن</Label>
                <Input
                  id="picker-ext-caption"
                  value={caption}
                  onChange={(e) => setCaption(e.target.value)}
                />
              </div>
            </div>

            <div className="flex justify-end gap-2">
              <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
                انصراف
              </Button>
              <Button type="button" onClick={handleConfirmExternal}>
                تأیید لینک تصویر
              </Button>
            </div>
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
