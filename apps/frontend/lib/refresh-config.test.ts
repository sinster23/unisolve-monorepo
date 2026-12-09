import { afterEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_DATA_REFRESH_INTERVAL_HOURS,
  isAdapterExpired,
  parseRefreshIntervalHours,
} from "./refresh-config";
import type { StoredSnapshot } from "./types";

const HOUR_MS = 3600_000;

function snapshotWithUpdatedAt(updatedAt: string): StoredSnapshot {
  return {
    platform: "leetcode",
    username: "user",
    profile_url: null,
    fetched_at: updatedAt,
    statistics: {
      total_solved: 1,
      easy_solved: null,
      medium_solved: null,
      hard_solved: null,
      total_submissions: null,
      accepted_submissions: null,
      language_stats: {},
      topic_stats: {},
      contest: null,
    },
    solved_problems: [],
    recent_submissions: [],
    activity: null,
    metadata: {
      auth_status: "not_required",
      solved_problems_status: "complete",
      solved_problems_expected: null,
      failed_sections: [],
      warnings: [],
      is_complete: true,
    },
    updated_at: updatedAt,
  };
}

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
  vi.useRealTimers();
});

describe("parseRefreshIntervalHours", () => {
  it.each<[string | undefined, number]>([
    [undefined, 24],
    ["", 24],
    ["   ", 24],
    ["0", 24],
    ["-1", 24],
    ["-0.5", 24],
    ["NaN", 24],
    ["Infinity", 24],
    ["-Infinity", 24],
    ["abc", 24],
    ["12", 12],
    [" 48 ", 48],
    ["0.5", 0.5],
  ])("parseRefreshIntervalHours(%j) === %d", (raw, expected) => {
    expect(parseRefreshIntervalHours(raw)).toBe(expected);
  });

  it("exposes default 24 hours", () => {
    expect(DEFAULT_DATA_REFRESH_INTERVAL_HOURS).toBe(24);
  });
});

describe("DATA_REFRESH_INTERVAL_HOURS and ADAPTER_TTL_MS", () => {
  it("defaults to 24h when NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS is unset", async () => {
    vi.stubEnv("NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS", "");
    vi.resetModules();

    const mod = await import("./refresh-config");

    expect(mod.DATA_REFRESH_INTERVAL_HOURS).toBe(24);
    expect(mod.ADAPTER_TTL_MS).toBe(24 * HOUR_MS);
  });

  it("overrides TTL when NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS is set", async () => {
    vi.stubEnv("NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS", "6");
    vi.resetModules();

    const mod = await import("./refresh-config");

    expect(mod.DATA_REFRESH_INTERVAL_HOURS).toBe(6);
    expect(mod.ADAPTER_TTL_MS).toBe(6 * HOUR_MS);
  });

  it("falls back to 24h when NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS is invalid or <= 0", async () => {
    vi.stubEnv("NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS", "0");
    vi.resetModules();

    const mod = await import("./refresh-config");

    expect(mod.DATA_REFRESH_INTERVAL_HOURS).toBe(24);
    expect(mod.ADAPTER_TTL_MS).toBe(24 * HOUR_MS);
  });
});

describe("isAdapterExpired", () => {
  it("returns true for missing or unparseable snapshots", () => {
    expect(isAdapterExpired(null)).toBe(true);
    expect(isAdapterExpired(undefined)).toBe(true);
    expect(isAdapterExpired(snapshotWithUpdatedAt(""))).toBe(true);
    expect(isAdapterExpired(snapshotWithUpdatedAt("not-a-timestamp"))).toBe(true);
  });

  it("returns false for future timestamps (age < 0)", () => {
    vi.useFakeTimers();
    const now = new Date("2026-06-01T12:00:00.000Z");
    vi.setSystemTime(now);

    const future = new Date(now.getTime() + 60_000).toISOString();
    expect(isAdapterExpired(snapshotWithUpdatedAt(future))).toBe(false);
  });

  it("treats age < ADAPTER_TTL_MS as fresh and age >= ADAPTER_TTL_MS as expired", () => {
    vi.useFakeTimers();
    const now = new Date("2026-06-01T12:00:00.000Z");
    vi.setSystemTime(now);

    const justFresh = new Date(now.getTime() - (24 * HOUR_MS - 1)).toISOString();
    const exactBoundary = new Date(now.getTime() - 24 * HOUR_MS).toISOString();
    const older = new Date(now.getTime() - 25 * HOUR_MS).toISOString();

    expect(isAdapterExpired(snapshotWithUpdatedAt(justFresh))).toBe(false);
    expect(isAdapterExpired(snapshotWithUpdatedAt(exactBoundary))).toBe(true);
    expect(isAdapterExpired(snapshotWithUpdatedAt(older))).toBe(true);
  });
});
