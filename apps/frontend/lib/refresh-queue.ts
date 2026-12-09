// Concurrency settings and worker pool for background adapter synchronization.
//
// Configured with NEXT_PUBLIC_SYNC_CONCURRENCY in apps/frontend/.env.local:
//   - unset or invalid -> DEFAULT_SYNC_CONCURRENCY
//   - positive integer -> max concurrent backend refreshes

export const DEFAULT_SYNC_CONCURRENCY = 4;

export function parseSyncConcurrency(raw: string | undefined): number {
  if (raw === undefined || raw.trim() === "") return DEFAULT_SYNC_CONCURRENCY;

  const value = Number(raw);
  if (!Number.isInteger(value) || value <= 0) return DEFAULT_SYNC_CONCURRENCY;

  return value;
}

/** Max concurrent background adapter refreshes. Defaults to 4. */
export const SYNC_CONCURRENCY = parseSyncConcurrency(process.env.NEXT_PUBLIC_SYNC_CONCURRENCY);

/**
 * Runs async tasks using a fixed-size worker pool.
 *
 * Starts up to `limit` tasks immediately, launching the next queued task as soon as a
 * slot frees. Individual task rejections are caught so one failure never stops the rest.
 */
export async function runWithConcurrency(
  tasks: Array<() => Promise<void>>,
  limit: number = SYNC_CONCURRENCY,
): Promise<void> {
  if (tasks.length === 0) return;

  const poolSize =
    Number.isNaN(limit) || limit < 1 ? 1 : Math.min(tasks.length, Math.floor(limit));
  let nextIndex = 0;

  async function worker(): Promise<void> {
    while (nextIndex < tasks.length) {
      const index = nextIndex;
      nextIndex += 1;
      const task = tasks[index];
      if (!task) continue;
      try {
        await task();
      } catch {
        // Keep the pool running when an individual task fails.
      }
    }
  }

  await Promise.all(Array.from({ length: poolSize }, () => worker()));
}
