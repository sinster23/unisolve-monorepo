import { afterEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_SYNC_CONCURRENCY,
  parseSyncConcurrency,
  runWithConcurrency,
} from "./refresh-queue";

function deferred<T = void>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
});

describe("parseSyncConcurrency", () => {
  it.each<[string | undefined, number]>([
    [undefined, 4],
    ["", 4],
    ["   ", 4],
    ["2", 2],
    ["10", 10],
    [" 3 ", 3],
    ["0", 4],
    ["-1", 4],
    ["abc", 4],
    ["2.5", 4],
  ])("parseSyncConcurrency(%j) === %i", (raw, expected) => {
    expect(parseSyncConcurrency(raw)).toBe(expected);
  });

  it("exposes the default of 4", () => {
    expect(DEFAULT_SYNC_CONCURRENCY).toBe(4);
  });
});

describe("SYNC_CONCURRENCY", () => {
  it("defaults to 4 when NEXT_PUBLIC_SYNC_CONCURRENCY is unset", async () => {
    vi.stubEnv("NEXT_PUBLIC_SYNC_CONCURRENCY", "");
    vi.resetModules();

    const mod = await import("./refresh-queue");

    expect(mod.SYNC_CONCURRENCY).toBe(4);
  });

  it("uses a positive integer from the environment", async () => {
    vi.stubEnv("NEXT_PUBLIC_SYNC_CONCURRENCY", "2");
    vi.resetModules();

    const mod = await import("./refresh-queue");

    expect(mod.SYNC_CONCURRENCY).toBe(2);
  });
});

describe("runWithConcurrency", () => {
  it("resolves immediately for an empty task list", async () => {
    await expect(runWithConcurrency([], 4)).resolves.toBeUndefined();
  });

  it("starts at most `limit` tasks and starts the next the moment a slot frees", async () => {
    const LIMIT = 4;
    const TOTAL = 10;
    const gates = Array.from({ length: TOTAL }, () => deferred());
    let active = 0;
    let maxActive = 0;
    let started = 0;
    const completed: number[] = [];

    const tasks = Array.from({ length: TOTAL }, (_, index) => async () => {
      started += 1;
      active += 1;
      maxActive = Math.max(maxActive, active);
      await gates[index].promise;
      active -= 1;
      completed.push(index);
    });

    const run = runWithConcurrency(tasks, LIMIT);

    await vi.waitFor(() => expect(started).toBe(LIMIT));
    expect(active).toBe(LIMIT);
    expect(maxActive).toBe(LIMIT);

    // Free exactly one slot: a queued task must start immediately, keeping the pool full.
    gates[0].resolve();
    await vi.waitFor(() => expect(started).toBe(LIMIT + 1));
    expect(active).toBe(LIMIT);

    for (let i = 1; i < TOTAL; i += 1) gates[i].resolve();
    await run;

    expect(maxActive).toBe(LIMIT);
    expect(completed).toHaveLength(TOTAL);
  });

  it("MEASURED: never exceeds a limit of 2 across 5 tasks, and completes all of them", async () => {
    const LIMIT = 2;
    const TOTAL = 5;
    const gates = Array.from({ length: TOTAL }, () => deferred());
    let active = 0;
    let maxActive = 0;
    let started = 0;
    const completed: number[] = [];

    const tasks = Array.from({ length: TOTAL }, (_, index) => async () => {
      started += 1;
      active += 1;
      maxActive = Math.max(maxActive, active);
      await gates[index].promise;
      active -= 1;
      completed.push(index);
    });

    const run = runWithConcurrency(tasks, LIMIT);

    await vi.waitFor(() => expect(started).toBe(LIMIT));
    expect(active).toBe(LIMIT);
    expect(maxActive).toBe(LIMIT);

    gates[0].resolve();
    await vi.waitFor(() => expect(started).toBe(LIMIT + 1));
    expect(active).toBe(LIMIT);

    for (let i = 1; i < TOTAL; i += 1) gates[i].resolve();
    await run;

    expect(maxActive).toBe(LIMIT);
    expect(completed).toHaveLength(TOTAL);
  });

  it("keeps running other tasks when one rejects", async () => {
    const order: string[] = [];
    const tasks = [
      async () => {
        order.push("a");
        throw new Error("fail a");
      },
      async () => {
        order.push("b");
      },
      async () => {
        order.push("c");
        throw new Error("fail c");
      },
      async () => {
        order.push("d");
      },
    ];

    await expect(runWithConcurrency(tasks, 2)).resolves.toBeUndefined();

    expect(order.sort()).toEqual(["a", "b", "c", "d"]);
  });
});
