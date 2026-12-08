import { Image as ImageIcon } from "lucide-react";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Card, CardContent } from "@/components/ui/card";
import type { MediaAssetDto, WordPressMediaMappingDto } from "@/lib/api/icpeClient";
import { faNumber } from "@/lib/format";
import { MEDIA_STATUS_META, WP_MEDIA_SYNC_STATUS_META, formatBytesFa } from "./mediaLabels";

interface MediaAssetGridProps {
  items: MediaAssetDto[];
  mappingsByAsset: Map<string, WordPressMediaMappingDto>;
  onSelect: (assetId: string) => void;
}

export function MediaAssetGrid({ items, mappingsByAsset, onSelect }: MediaAssetGridProps) {
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
      {items.map((asset) => {
        const statusMeta = MEDIA_STATUS_META[asset.status];
        const wpMapping = mappingsByAsset.get(asset.id);
        const wpMeta = wpMapping ? WP_MEDIA_SYNC_STATUS_META[wpMapping.sync_status] : null;
        const thumbSrc = asset.thumb_url ?? asset.preview_url;

        return (
          <Card key={asset.id} className="overflow-hidden transition-shadow hover:shadow-md">
            <button
              type="button"
              onClick={() => onSelect(asset.id)}
              aria-label={`مشاهده جزئیات ${asset.title || asset.original_filename}`}
              className="block w-full text-start focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <div className="relative flex h-40 w-full items-center justify-center bg-muted/40">
                {thumbSrc ? (
                  <img
                    src={thumbSrc}
                    alt={asset.alt_text || asset.title || asset.original_filename}
                    loading="lazy"
                    className="h-full w-full object-cover"
                  />
                ) : (
                  <ImageIcon className="size-8 text-muted-foreground" aria-hidden="true" />
                )}
              </div>
              <CardContent className="space-y-2 p-3">
                <p className="truncate text-sm font-medium">
                  {asset.title || asset.original_filename}
                </p>
                <div className="flex flex-wrap items-center gap-1.5">
                  <StatusBadge tone={statusMeta.tone}>{statusMeta.label}</StatusBadge>
                  {wpMeta && <StatusBadge tone={wpMeta.tone}>WP: {wpMeta.label}</StatusBadge>}
                </div>
                <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                  <span dir="ltr">{asset.width > 0 ? `${asset.width}×${asset.height}` : "—"}</span>
                  <span>{formatBytesFa(asset.byte_size)}</span>
                  <span>استفاده: {faNumber(asset.usage_count)}</span>
                </div>
              </CardContent>
            </button>
          </Card>
        );
      })}
    </div>
  );
}
