import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Loader2, Trash2 } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { IcpeApiError, icpeClient, type MediaAssetDto } from "@/lib/api/icpeClient";
import { mediaKeys } from "./mediaKeys";
import { formatMediaError } from "./mediaLabels";

interface MediaDeleteDialogProps {
  asset: MediaAssetDto;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted: () => void;
}

export function MediaDeleteDialog({
  asset,
  open,
  onOpenChange,
  onDeleted,
}: MediaDeleteDialogProps) {
  const queryClient = useQueryClient();
  const [deleting, setDeleting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [isProtectedConflict, setIsProtectedConflict] = useState(false);

  const handleDelete = async () => {
    setDeleting(true);
    setErrorMsg(null);
    setIsProtectedConflict(false);
    try {
      await icpeClient.deleteMediaAsset(asset.id);
      queryClient.removeQueries({ queryKey: mediaKeys.detail(asset.id) });
      await queryClient.invalidateQueries({ queryKey: mediaKeys.lists() });
      onOpenChange(false);
      onDeleted();
    } catch (err) {
      if (err instanceof IcpeApiError && err.status === 409) {
        setIsProtectedConflict(true);
        setErrorMsg(
          "این تصویر در ارجاعات محافظت‌شده مقالات استفاده شده است و تا زمان حذف ارجاع یا جایگزینی در مقاله قابل حذف موقت نیست.",
        );
      } else {
        setErrorMsg(formatMediaError(err));
      }
    } finally {
      setDeleting(false);
    }
  };

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) {
          setErrorMsg(null);
          setIsProtectedConflict(false);
        }
        onOpenChange(next);
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>حذف موقت تصویر از کتابخانه</AlertDialogTitle>
          <AlertDialogDescription>
            تصویر «{asset.title || asset.original_filename}» به‌صورت موقت حذف می‌شود و تا ۷ روز پیش
            از پاک‌سازی نهایی در چرخه نگهداری باقی می‌ماند.
          </AlertDialogDescription>
        </AlertDialogHeader>

        {errorMsg && (
          <Alert variant="destructive">
            <AlertTriangle className="size-4" />
            <AlertTitle>
              {isProtectedConflict ? "امکان حذف وجود ندارد (ارجاع فعال)" : "خطا در حذف تصویر"}
            </AlertTitle>
            <AlertDescription>{errorMsg}</AlertDescription>
          </Alert>
        )}

        <AlertDialogFooter className="gap-2">
          <AlertDialogCancel disabled={deleting}>انصراف</AlertDialogCancel>
          <Button
            type="button"
            variant="destructive"
            disabled={deleting}
            onClick={() => void handleDelete()}
          >
            {deleting ? (
              <>
                <Loader2 className="size-4 animate-spin" />
                در حال حذف…
              </>
            ) : (
              <>
                <Trash2 className="size-4" />
                تأیید حذف موقت
              </>
            )}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
