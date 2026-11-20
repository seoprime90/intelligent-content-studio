/** Pure filter → sort → paginate helper for Keyword Intelligence tables. */
export type SortDir = "asc" | "desc";

export interface TableQuery<T> {
  search?: string;
  searchText?: (row: T) => string;
  filters?: ((row: T) => boolean)[];
  sortValue?: (row: T) => string | number | null;
  sortDir?: SortDir;
  page: number; // 1-based
  pageSize: number;
}

export function queryRows<T>(rows: T[], q: TableQuery<T>) {
  const term = q.search?.trim().toLowerCase();
  let out = rows.filter(
    (r) =>
      (!term || !q.searchText || q.searchText(r).toLowerCase().includes(term)) &&
      (q.filters ?? []).every((f) => f(r)),
  );
  if (q.sortValue) {
    const get = q.sortValue;
    const dir = q.sortDir === "desc" ? -1 : 1;
    out = [...out].sort((a, b) => {
      const x = get(a);
      const y = get(b);
      if (x === y) return 0;
      if (x === null) return 1; // nulls always last
      if (y === null) return -1;
      if (typeof x === "number" && typeof y === "number") return (x - y) * dir;
      return String(x).localeCompare(String(y), "fa") * dir;
    });
  }
  const total = out.length;
  const pageCount = Math.max(1, Math.ceil(total / q.pageSize));
  const page = Math.min(Math.max(1, q.page), pageCount);
  return {
    rows: out.slice((page - 1) * q.pageSize, page * q.pageSize),
    total,
    page,
    pageCount,
  };
}
