import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { SectionCard } from "@/components/common/SectionCard";
import { DemoBadge } from "@/components/common/DemoBadge";
import { StatusBadge } from "@/components/common/StatusBadge";
import { LIFECYCLE } from "@/config/lifecycle";
import { faDate, faNumber } from "@/lib/format";
import type { ContentProject } from "@/types/domain";

export function RecentProjectsTable({ projects }: { projects: ContentProject[] }) {
  return (
    <SectionCard
      title="پروژه‌های اخیر"
      description="آخرین پروژه‌های محتوایی به‌روزشده"
      actions={<DemoBadge />}
      bodyClassName="p-0"
    >
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="text-start">عنوان پروژه</TableHead>
            <TableHead className="hidden text-start md:table-cell">کلمه کلیدی اصلی</TableHead>
            <TableHead className="text-start">مرحله</TableHead>
            <TableHead className="hidden text-start sm:table-cell">مقالات</TableHead>
            <TableHead className="hidden text-start lg:table-cell">آخرین تغییر</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {projects.map((p) => (
            <TableRow key={p.id}>
              <TableCell className="py-3">
                <p className="font-medium">{p.title}</p>
                <p className="text-xs text-muted-foreground">{p.owner}</p>
              </TableCell>
              <TableCell className="hidden text-muted-foreground md:table-cell">
                {p.primaryKeyword}
              </TableCell>
              <TableCell>
                <StatusBadge tone={LIFECYCLE[p.stage].tone}>{LIFECYCLE[p.stage].label}</StatusBadge>
              </TableCell>
              <TableCell className="hidden tabular sm:table-cell">
                {faNumber(p.articleCount)}
              </TableCell>
              <TableCell className="hidden text-xs text-muted-foreground lg:table-cell">
                {faDate(p.updatedAt)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </SectionCard>
  );
}
