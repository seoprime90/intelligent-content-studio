import type {
  WorkflowApprovalRequestDto,
  WorkflowRunDto,
  WorkflowRunStatus,
} from "@/types/workflows";

export const INBOX_RUN_PAGE_SIZE = 50;
export const INBOX_HYDRATE_CONCURRENCY = 5;

export interface WorkflowInboxClient {
  listWorkflowRuns: (params?: {
    status?: WorkflowRunStatus | undefined;
    limit?: number | undefined;
    offset?: number | undefined;
  }) => Promise<WorkflowRunDto[]>;
  getWorkflowRun: (runId: string) => Promise<WorkflowRunDto>;
}

/**
 * Maps over `items` with at most `concurrency` in-flight promises at once,
 * preserving the original input order.
 */
export async function mapWithConcurrency<T, R>(
  items: readonly T[],
  concurrency: number,
  worker: (item: T) => Promise<R>,
): Promise<R[]> {
  if (items.length === 0) return [];
  const limit = Math.max(1, Math.floor(concurrency));
  const results = new Array<R>(items.length);
  let nextIndex = 0;

  async function runWorker(): Promise<void> {
    while (true) {
      const idx = nextIndex;
      nextIndex += 1;
      if (idx >= items.length) {
        return;
      }
      results[idx] = await worker(items[idx]!);
    }
  }

  const workerCount = Math.min(limit, items.length);
  await Promise.all(Array.from({ length: workerCount }, () => runWorker()));
  return results;
}

/**
 * Paginates through all `waiting_approval` workflow runs and hydrates their
 * detail payloads with bounded concurrency to collect every pending approval.
 */
export async function loadPendingWorkflowApprovals(
  client: WorkflowInboxClient,
  options?: {
    pageSize?: number;
    concurrency?: number;
  },
): Promise<WorkflowApprovalRequestDto[]> {
  const pageSize = Math.max(1, Math.min(200, options?.pageSize ?? INBOX_RUN_PAGE_SIZE));
  const concurrency = Math.max(1, options?.concurrency ?? INBOX_HYDRATE_CONCURRENCY);

  const seenRunIds = new Set<string>();
  const waitingRuns: WorkflowRunDto[] = [];
  let offset = 0;

  while (true) {
    const batch = await client.listWorkflowRuns({
      status: "waiting_approval",
      limit: pageSize,
      offset,
    });
    for (const run of batch) {
      if (!seenRunIds.has(run.id)) {
        seenRunIds.add(run.id);
        waitingRuns.push(run);
      }
    }
    if (batch.length < pageSize) {
      break;
    }
    offset += batch.length;
  }

  if (waitingRuns.length === 0) {
    return [];
  }

  const details = await mapWithConcurrency(waitingRuns, concurrency, (run) =>
    client.getWorkflowRun(run.id),
  );

  const seenApprovalIds = new Set<string>();
  const pending: WorkflowApprovalRequestDto[] = [];
  for (const detail of details) {
    for (const appr of detail.approvals ?? []) {
      if (appr.status === "pending" && !seenApprovalIds.has(appr.id)) {
        seenApprovalIds.add(appr.id);
        pending.push(appr);
      }
    }
  }

  return pending;
}
