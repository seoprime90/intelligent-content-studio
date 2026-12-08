import { Image as ImageIcon } from "lucide-react";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { MediaAssetDto, WordPressMediaMappingDto } from "@/lib/api/icpeClient";
import { faDate, faNumber } from "@/lib/format";
import { MEDIA_STATUS_META, WP_MEDIA_SYNC_STATUS_META, formatBytesFa } from "./mediaLabels";

interface MediaAssetTableProps {
  items: MediaAssetDto[];
  mappingsByAsset: Map<string, WordPressMediaMappingDto>;
  onSelect: (assetId: string) => void;
}

export function MediaAssetTable({ items, mappingsByAsset, onSelect }: MediaAssetTableProps) {
  return (
    <div className="overflow-x-auto rounded-xl border bg-card">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>تصویر</TableHead>
            <TableHead>عنوان</TableHead>
            <TableHead>وضعیت</TableHead>
            <TableHead>وردپرس</TableHead>
            <TableHead>ابعاد / حجم</TableHead>
            <TableHead>ارجاعات</TableHead>
            <TableHead>تاریخ</TableHead>
            <TableHead className="text-end">عملیات</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {items.map((asset) => {
            const statusMeta = MEDIA_STATUS_META[asset.status];
            const wpMapping = mappingsByAsset.get(asset.id);
            const wpMeta = wpMapping ? WP_MEDIA_SYNC_STATUS_META[wpMapping.sync_status] : null;
            const thumbSrc = asset.thumb_url ?? asset.preview_url;

            return (
              <TableRow key={asset.id}>
                <TableCell>
                  <div className="flex size-10 items-center justify-center overflow-hidden rounded border bg-muted/40">
                    {thumbSrc ? (
                      <img
                        src={thumbSrc}
                        alt={asset.alt_text || asset.title || asset.original_filename}
                        loading="lazy"
                        className="size-full object-cover"
                      />
                    ) : (
                      <ImageIcon className="size-4 text-muted-foreground" aria-hidden="true" />
                    )}
                  </div>
                </TableCell>
                <TableCell className="max-w-[200px] truncate font-medium">
                  {asset.title || asset.original_filename}
                </TableCell>
                <TableCell>
                  <StatusBadge tone={statusMeta.tone}>{statusMeta.label}</StatusBadge>
                </TableCell>
                <TableCell>
                  {wpMeta ? (
                    <StatusBadge tone={wpMeta.tone}>{wpMeta.label}</StatusBadge>
                  ) : (
                    <span className="text-xs text-muted-foreground">همگام‌سازی نشده</span>
                  )}
                </TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  <span dir="ltr">{asset.width > 0 ? `${asset.width}×${asset.height}` : "—"}</span>{" "}
                  • {formatBytesFa(asset.byte_size)}
                </TableCell>
                <TableCell className="text-xs">{faNumber(asset.usage_count)}</TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  {faDate(asset.created_at)}
                </TableCell>
                <TableCell className="text-end">
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    onClick={() => onSelect(asset.id)}
                  >
                    جزئیات
                  </Button>
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </div>
  );
}
