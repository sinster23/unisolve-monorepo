// @vitest-environment happy-dom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { ProfileResponse, RefreshStatus, StoredSnapshot } from "./types";

// happy-dom does not always expose the static `AbortSignal.timeout` used by lib/gist-sync.ts.
if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout !== "function") {
  Object.defineProperty(AbortSignal, "timeout", {
    value: () => new AbortController().signal,
    configurable: true,
  });
}

// NEXT_PUBLIC_SYNC_CONCURRENCY is read once, when lib/refresh-queue.ts is first evaluated.
// Stubbing it before the module is first imported is what makes SYNC_CONCURRENCY === 2 here.
type HookFn = typeof import("./use-dashboard-data").useDashboardData;
type ClearFn = typeof import("./platform-cache").clearPlatformCache;

let useDashboardData!: HookFn;
let clearPlatformCache!: ClearFn;
let clearProfileCache!: ClearFn;
let SYNC_CONCURRENCY!: number;

beforeAll(async () => {
  vi.stubEnv("NEXT_PUBLIC_SYNC_CONCURRENCY", "2");
  const dashboard = await import("./use-dashboard-data");
  const platformCache = await import("./platform-cache");
  const profileCache = await import("./profile-cache");
  const queue = await import("./refresh-queue");
  useDashboardData = dashboard.useDashboardData;
  clearPlatformCache = platformCache.clearPlatformCache;
  clearProfileCache = profileCache.clearProfileCache;
  SYNC_CONCURRENCY = queue.SYNC_CONCURRENCY;
  expect(SYNC_CONCURRENCY).toBe(2);
});

afterAll(() => {
  vi.unstubAllEnvs();
});

// --- Instrumented fake fetch -------------------------------------------------

type Lane = "github" | "profile" | "refresh";

function laneFor(url: string): Lane {
  if (url.includes("api.github.com")) return "github";
  if (url.includes("/api/refresh/")) return "refresh";
  return "profile";
}

function urlOf(input: string | URL | Request): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.href;
  return input.url;
}

function methodOf(input: string | URL | Request, init?: RequestInit): string {
  if (init?.method) return init.method.toUpperCase();
  if (typeof Request !== "undefined" && input instanceof Request) return input.method.toUpperCase();
  return "GET";
}

function platformFromUrl(url: string): string {
  const marker = "/api/refresh/";
  return decodeURIComponent(url.slice(url.indexOf(marker) + marker.length));
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

interface HeldRequest {
  lane: Lane;
  url: string;
  method: string;
  settle: (response: Response) => void;
  fail: (error: unknown) => void;
}

interface AutoRule {
  lane: Lane;
  test: (url: string, method: string) => boolean;
  respond: (url: string, method: string) => Response;
}

class FakeFetch {
  readonly calls: Array<{ url: string; method: string; lane: Lane }> = [];
  readonly active: Record<Lane, number> = { github: 0, profile: 0, refresh: 0 };
  readonly maxActive: Record<Lane, number> = { github: 0, profile: 0, refresh: 0 };
  readonly held: HeldRequest[] = [];
  private readonly autoRules: AutoRule[] = [];
  private readonly holdRules: Array<{ lane: Lane; test: (url: string, method: string) => boolean }> = [];

  auto(
    lane: Lane,
    test: (url: string, method: string) => boolean,
    respond: (url: string, method: string) => Response,
  ): void {
    this.autoRules.push({ lane, test, respond });
  }

  hold(lane: Lane, test: (url: string, method: string) => boolean): void {
    this.holdRules.push({ lane, test });
  }

  autoGist(respond: () => Response): void {
    this.auto("github", (url) => url.startsWith("https://api.github.com/gists/"), respond);
  }

  holdRefresh(): void {
    this.hold("refresh", (url, method) => url.includes("/api/refresh/") && method === "POST");
  }

  readonly fetchImpl = async (input: string | URL | Request, init?: RequestInit): Promise<Response> => {
    const url = urlOf(input);
    const method = methodOf(input, init);
    const lane = laneFor(url);
    this.calls.push({ url, method, lane });
    this.active[lane] += 1;
    this.maxActive[lane] = Math.max(this.maxActive[lane], this.active[lane]);
    try {
      const holdRule = this.holdRules.find((rule) => rule.lane === lane && rule.test(url, method));
      if (holdRule) {
        const gate = deferred<Response>();
        this.held.push({ lane, url, method, settle: gate.resolve, fail: gate.reject });
        return await gate.promise;
      }
      const autoRule = this.autoRules.find((rule) => rule.lane === lane && rule.test(url, method));
      if (autoRule) return await autoRule.respond(url, method);
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    } finally {
      this.active[lane] -= 1;
    }
  };

  refreshCalls(): number {
    return this.calls.filter((call) => call.lane === "refresh").length;
  }

  waitForHeld(count: number, lane?: Lane): Promise<unknown> {
    return vi.waitFor(() => {
      const list = lane ? this.held.filter((request) => request.lane === lane) : this.held;
      expect(list.length).toBeGreaterThanOrEqual(count);
    });
  }

  settleNext(lane: Lane, respond: (request: { url: string; method: string }) => Response): void {
    const index = this.held.findIndex((request) => request.lane === lane);
    if (index === -1) throw new Error(`No held ${lane} request to settle`);
    const [request] = this.held.splice(index, 1);
    request.settle(respond({ url: request.url, method: request.method }));
  }

  cleanup(): void {
    for (const request of this.held.splice(0)) {
      request.fail(new Error("test teardown"));
    }
  }
}

// --- Fixtures ----------------------------------------------------------------

const PROFILE_KEY = "dpa:profile:v1";
const PLATFORM_PREFIX = "dpa:platform:v1:";
const GIST_ID = "gistid123";
const GIST_URL = `https://gist.github.com/octocat/${GIST_ID}`;
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;

const expiredUpdatedAt = () => new Date(Date.now() - 25 * HOUR).toISOString();
const newestUpdatedAt = () => new Date().toISOString();

function jsonResponse(body: unknown, status = 200, headers?: Record<string, string>): Response {
  return new Response(typeof body === "string" ? body : JSON.stringify(body), { status, headers });
}

function snapshot(platform: string, updatedAt = newestUpdatedAt(), totalSolved = 1): StoredSnapshot {
  return {
    platform,
    username: "user",
    profile_url: null,
    fetched_at: updatedAt,
    statistics: {
      total_solved: totalSolved,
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

function profilePayload(platforms: string[], gistUrl: string | null = GIST_URL): ProfileResponse {
  return {
    gist_id: gistUrl ? (gistUrl.split("/").pop() ?? null) : null,
    gist_url: gistUrl,
    configured_platforms: Object.fromEntries(
      platforms.map((platform) => [platform, `https://cdn.simpleicons.org/${platform}`]),
    ),
  };
}

function refreshResponse(
  platform: string,
  snap: StoredSnapshot | null,
  status: RefreshStatus = "refreshed",
): Response {
  return jsonResponse({
    platform,
    status,
    updated: snap !== null,
    reason: "checked",
    snapshot: snap,
    file_url: null,
  });
}

function seedProfile(profile: ProfileResponse, savedAt = Date.now()): void {
  window.localStorage.setItem(PROFILE_KEY, JSON.stringify({ savedAt, profile }));
}

function seedPlatform(platform: string, snap: StoredSnapshot, savedAt = Date.now()): void {
  window.localStorage.setItem(
    PLATFORM_PREFIX + platform,
    JSON.stringify({ savedAt, snapshot: snap, fileUrl: null }),
  );
}

function totalSolved(result: { current: ReturnType<HookFn> }, platform: string): number | null | undefined {
  return result.current.states[platform]?.snapshot?.statistics.total_solved;
}

// --- Harness -----------------------------------------------------------------

function useHarness(): ReturnType<HookFn> {
  return useDashboardData();
}

function renderHarness() {
  return renderHook(useHarness);
}

let fake: FakeFetch;

beforeEach(() => {
  window.localStorage.clear();
  clearPlatformCache();
  clearProfileCache();
  fake = new FakeFetch();
  vi.stubGlobal("fetch", fake.fetchImpl);
});

afterEach(() => {
  cleanup();
  fake.cleanup();
  vi.unstubAllGlobals();
});

describe("useDashboardData concurrency from NEXT_PUBLIC_SYNC_CONCURRENCY", () => {
  it("23. MEASURED: with SYNC_CONCURRENCY=2 at most two adapters run at once, and all five complete", async () => {
    const platforms = ["p1", "p2", "p3", "p4", "p5"];
    seedProfile(profilePayload(platforms));
    for (const platform of platforms) seedPlatform(platform, snapshot(platform, expiredUpdatedAt(), 1));
    fake.autoGist(() => jsonResponse({ files: {} }));
    fake.holdRefresh();

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));

    await fake.waitForHeld(2, "refresh");
    expect(fake.active.refresh).toBe(2);
    expect(fake.refreshCalls()).toBe(2); // the third has not started
    expect(fake.maxActive.refresh).toBe(2);

    // Give the pool time to (incorrectly) start a third task; it must not.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(fake.refreshCalls()).toBe(2);
    expect(fake.maxActive.refresh).toBe(2);

    for (let settled = 0; settled < platforms.length; settled += 1) {
      await fake.waitForHeld(1, "refresh");
      await act(async () => {
        fake.settleNext("refresh", ({ url }) => {
          const platform = platformFromUrl(url);
          return refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 50));
        });
      });
    }

    await waitFor(() =>
      expect(platforms.every((platform) => totalSolved(result, platform) === 50)).toBe(true),
    );

    expect(fake.refreshCalls()).toBe(5);
    expect(fake.maxActive.refresh).toBe(2);
    expect(fake.maxActive.refresh).toBeLessThanOrEqual(SYNC_CONCURRENCY);
  });
});
