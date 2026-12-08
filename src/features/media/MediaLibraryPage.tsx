import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  ChevronLeft,
  ChevronRight,
  Images,
  LayoutGrid,
  List,
  Plus,
  RefreshCw,
  Search,
} from "lucide-react";
import { DemoBadge } from "@/components/common/DemoBadge";
import { EmptyState } from "@/components/common/EmptyState";
import { PageHeader } from "@/components/common/PageHeader";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { useAuth } from "@/features/auth/useAuth";
import { SiteHydrationGate, useSites } from "@/features/keywords/SiteContext";
import { SiteSelector } from "@/features/keywords/SiteSelector";
import {
  icpeClient,
  type MediaAssetStatus,
  type WordPressMediaMappingDto,
} from "@/lib/api/icpeClient";
import { faNumber } from "@/lib/format";
import { MediaAssetDetailSheet } from "./MediaAssetDetailSheet";
import { MediaAssetGrid } from "./MediaAssetGrid";
import { MediaAssetTable } from "./MediaAssetTable";
import { MediaUploadDropzone } from "./MediaUploadDropzone";
import { mediaKeys, type MediaListFilters } from "./mediaKeys";
import { MEDIA_CATEGORIES, MEDIA_STATUS_META, formatMediaError } from "./mediaLabels";

const PAGE_SIZE = 24;

export function MediaLibraryPage() {
  return (
    <SiteHydrationGate>
      <MediaLibraryContent />
    </SiteHydrationGate>
  );
}

function MediaLibraryContent() {
  const { mode, activeSiteId } = useSites();
  const isLive = mode === "live";
  const { activeTenant } = useAuth();
  const role = activeTenant?.role ?? "viewer";
  const canEdit = role === "owner" || role === "admin" || role === "editor";

  const [viewMode, setViewMode] = useState<"grid" | "list">("grid");
  const [showUpload, setShowUpload] = useState(false);
  const [searchInput, setSearchInput] = useState("");
  const [debouncedQ, setDebouncedQ] = useState("");
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [siteFilterOnly, setSiteFilterOnly] = useState(false);
  const [offset, setOffset] = useState(0);
  const [selectedAssetId, setSelectedAssetId] = useState<string | null>(null);

  useEffect(() => {
    const t = setTimeout(() => {
      setDebouncedQ(searchInput.trim());
      setOffset(0);
    }, 300);
    return () => clearTimeout(t);
  }, [searchInput]);

  const filters: MediaListFilters = {
    siteId: siteFilterOnly && activeSiteId ? activeSiteId : undefined,
    category: categoryFilter !== "all" ? categoryFilter : undefined,
    status: statusFilter !== "all" ? (statusFilter as MediaAssetStatus) : undefined,
    q: debouncedQ || undefined,
    limit: PAGE_SIZE,
    offset,
  };

  const listQuery = useQuery({
    queryKey: mediaKeys.list(filters),
    enabled: isLive,
    staleTime: 60_000,
    queryFn: () => icpeClient.listMediaAssets(filters),
  });

  const wpMappingsQuery = useQuery({
    queryKey: activeSiteId
      ? mediaKeys.wpMappings(activeSiteId)
      : ["icpe", "wp-media-mappings", "none"],
    enabled: isLive && Boolean(activeSiteId),
    staleTime: 30_000,
    queryFn: () => icpeClient.listSiteWordPressMediaMappings(activeSiteId!),
  });

  const mappingsByAsset = useMemo(() => {
    const map = new Map<string, WordPressMediaMappingDto>();
    for (const m of wpMappingsQuery.data ?? []) {
      map.set(m.media_asset_id, m);
    }
    return map;
  }, [wpMappingsQuery.data]);

  const items = listQuery.data?.items ?? [];
  const total = listQuery.data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const currentPage = Math.floor(offset / PAGE_SIZE) + 1;

  return (
    <div className="space-y-6">
      <PageHeader
        title="رسانه و تصاویر"
        description="مدیریت کتابخانه تصاویر، متادیتای فارسی، بهینه‌سازی WebP و همگام‌سازی با وردپرس."
        meta={
          <div className="flex flex-wrap items-center gap-2">
            {isLive ? <StatusBadge tone="success">متصل به FastAPI</StatusBadge> : <DemoBadge />}
            {canEdit && isLive && (
              <Button type="button" size="sm" onClick={() => setShowUpload((v) => !v)}>
                <Plus className="size-4" />
                {showUpload ? "بستن بخش بارگذاری" : "بارگذاری تصویر جدید"}
              </Button>
            )}
          </div>
        }
      />

      {!isLive ? (
        <EmptyState
          icon={Images}
          title="اتصال زنده به بک‌اند برقرار نیست"
          description="برای بارگذاری و مدیریت تصاویر، اتصال زنده به FastAPI و MinIO لازم است."
        />
      ) : (
        <>
          {showUpload && canEdit && (
            <MediaUploadDropzone
              siteId={activeSiteId ?? undefined}
              onUploaded={(asset) => setSelectedAssetId(asset.id)}
            />
          )}

          <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-card p-3">
            <SiteSelector />

            <div className="relative min-w-[200px] flex-1">
              <Search
                className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
                aria-hidden="true"
              />
              <Input
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="جستجو در عنوان، متن جایگزین یا نام فایل…"
                aria-label="جستجو در کتابخانه رسانه"
                className="ps-9"
              />
            </div>

            <Select
              value={categoryFilter}
              onValueChange={(val) => {
                setCategoryFilter(val);
                setOffset(0);
              }}
            >
              <SelectTrigger className="w-40" aria-label="فیلتر دسته‌بندی">
                <SelectValue placeholder="دسته‌بندی" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">همه دسته‌بندی‌ها</SelectItem>
                {MEDIA_CATEGORIES.map((c) => (
                  <SelectItem key={c.value} value={c.value}>
                    {c.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            <Select
              value={statusFilter}
              onValueChange={(val) => {
                setStatusFilter(val);
                setOffset(0);
              }}
            >
              <SelectTrigger className="w-36" aria-label="فیلتر وضعیت">
                <SelectValue placeholder="وضعیت" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">همه وضعیت‌ها</SelectItem>
                {(Object.keys(MEDIA_STATUS_META) as MediaAssetStatus[]).map((st) => (
                  <SelectItem key={st} value={st}>
                    {MEDIA_STATUS_META[st].label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            {activeSiteId && (
              <Button
                type="button"
                size="sm"
                variant={siteFilterOnly ? "default" : "outline"}
                onClick={() => {
                  setSiteFilterOnly((v) => !v);
                  setOffset(0);
                }}
              >
                فقط تصاویر سایت فعال
              </Button>
            )}

            <div className="ms-auto flex items-center gap-1 rounded-lg border p-0.5">
              <Button
                type="button"
                size="icon"
                variant={viewMode === "grid" ? "secondary" : "ghost"}
                aria-label="نمای شبکه‌ای"
                onClick={() => setViewMode("grid")}
              >
                <LayoutGrid className="size-4" />
              </Button>
              <Button
                type="button"
                size="icon"
                variant={viewMode === "list" ? "secondary" : "ghost"}
                aria-label="نمای فهرستی"
                onClick={() => setViewMode("list")}
              >
                <List className="size-4" />
              </Button>
            </div>
          </div>

          {listQuery.isLoading && (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
              {Array.from({ length: 8 }).map((_, i) => (
                <Skeleton key={i} className="h-60 w-full rounded-xl" />
              ))}
            </div>
          )}

          {listQuery.isError && (
            <Alert variant="destructive">
              <AlertTitle>خطا در دریافت کتابخانه رسانه</AlertTitle>
              <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
                <span>{formatMediaError(listQuery.error)}</span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => void listQuery.refetch()}
                >
                  <RefreshCw className="size-3.5" />
                  تلاش مجدد
                </Button>
              </AlertDescription>
            </Alert>
          )}

          {!listQuery.isLoading && !listQuery.isError && items.length === 0 && (
            <EmptyState
              icon={Images}
              title="تصویری یافت نشد"
              description={
                canEdit
                  ? "برای شروع، یک تصویر جدید با فرمت JPEG، PNG یا WebP بارگذاری کنید."
                  : "هیچ تصویری با فیلترهای انتخاب‌شده پیدا نشد."
              }
            >
              {canEdit && !showUpload && (
                <Button type="button" onClick={() => setShowUpload(true)}>
                  <Plus className="size-4" />
                  بارگذاری اولین تصویر
                </Button>
              )}
            </EmptyState>
          )}

          {!listQuery.isLoading && !listQuery.isError && items.length > 0 && (
            <>
              {viewMode === "grid" ? (
                <MediaAssetGrid
                  items={items}
                  mappingsByAsset={mappingsByAsset}
                  onSelect={(id) => setSelectedAssetId(id)}
                />
              ) : (
                <MediaAssetTable
                  items={items}
                  mappingsByAsset={mappingsByAsset}
                  onSelect={(id) => setSelectedAssetId(id)}
                />
              )}

              {total > PAGE_SIZE && (
                <div className="flex items-center justify-between border-t pt-4 text-xs text-muted-foreground">
                  <span>
                    نمایش صفحه {faNumber(currentPage)} از {faNumber(totalPages)} (مجموع{" "}
                    {faNumber(total)} تصویر)
                  </span>
                  <div className="flex items-center gap-2">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={offset === 0}
                      onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                    >
                      <ChevronRight className="size-4" />
                      قبلی
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={offset + PAGE_SIZE >= total}
                      onClick={() => setOffset(offset + PAGE_SIZE)}
                    >
                      بعدی
                      <ChevronLeft className="size-4" />
                    </Button>
                  </div>
                </div>
              )}
            </>
          )}

          <MediaAssetDetailSheet
            assetId={selectedAssetId}
            siteId={activeSiteId}
            canEdit={canEdit}
            onClose={() => setSelectedAssetId(null)}
          />
        </>
      )}
    </div>
  );
}
