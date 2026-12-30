// @vitest-environment happy-dom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearPlatformCache } from "./platform-cache";
import { clearProfileCache, readProfileCache } from "./profile-cache";
import { SYNC_CONCURRENCY } from "./refresh-queue";
import { compareUpdatedAt, useDashboardData, type DashboardData } from "./use-dashboard-data";
import type {
  OwnerProfile,
  ProfileResponse,
  RefreshResponse,
  RefreshStatus,
  StoredSnapshot,
} from "./types";

// happy-dom does not always expose the static `AbortSignal.timeout` that lib/gist-sync.ts uses.
// The value only matters for real network aborts, so a never-aborting signal is fine here.
if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout !== "function") {
  Object.defineProperty(AbortSignal, "timeout", {
    value: () => new AbortController().signal,
    configurable: true,
  });
}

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

  autoProfile(profile: () => ProfileResponse): void {
    this.auto("profile", (url, method) => url.includes("/api/profile") && method === "GET", () => jsonResponse(profile()));
  }

  autoGist(respond: () => Response): void {
    this.auto("github", (url) => url.startsWith("https://api.github.com/gists/"), respond);
  }

  autoRefresh(respond: (platform: string) => Response): void {
    this.auto(
      "refresh",
      (url, method) => url.includes("/api/refresh/") && method === "POST",
      (url) => respond(platformFromUrl(url)),
    );
  }

  holdRefresh(): void {
    this.hold("refresh", (url, method) => url.includes("/api/refresh/") && method === "POST");
  }

  holdGist(): void {
    this.hold("github", (url) => url.startsWith("https://api.github.com/gists/"));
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

  count(substring: string): number {
    return this.calls.filter((call) => call.url.includes(substring)).length;
  }

  callsIn(lane: Lane): Array<{ url: string; method: string; lane: Lane }> {
    return this.calls.filter((call) => call.lane === lane);
  }

  refreshCalls(): number {
    return this.callsIn("refresh").length;
  }

  githubCalls(): number {
    return this.callsIn("github").length;
  }

  refreshPlatforms(): string[] {
    return this.callsIn("refresh").map((call) => platformFromUrl(call.url));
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

  settlePlatform(platform: string, respond: (platform: string, url: string) => Response): void {
    const suffix = `/api/refresh/${encodeURIComponent(platform)}`;
    const index = this.held.findIndex(
      (request) => request.lane === "refresh" && request.url.endsWith(suffix),
    );
    if (index === -1) throw new Error(`No held refresh request for ${platform}`);
    const [request] = this.held.splice(index, 1);
    request.settle(respond(platform, request.url));
  }

  failNext(lane: Lane, error: unknown): void {
    const index = this.held.findIndex((request) => request.lane === lane);
    if (index === -1) throw new Error(`No held ${lane} request to fail`);
    const [request] = this.held.splice(index, 1);
    request.fail(error);
  }

  /** Rejects any request a test left held, so it cannot leak into the next test. */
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
const GIST_URL_2 = "https://gist.github.com/octocat/gistid456";

const EMPTY_OWNER: OwnerProfile = {
  name: null,
  username: null,
  headline: null,
  bio: null,
  avatar_url: null,
  banner_url: null,
  location: null,
  organization: null,
  joined_year: null,
  links: { github: null, linkedin: null, youtube: null, portfolio: null },
};
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;

const freshUpdatedAt = () => new Date(Date.now() - 5 * MINUTE).toISOString();
const twoHoursAgoUpdatedAt = () => new Date(Date.now() - 2 * HOUR).toISOString();
const expiredUpdatedAt = () => new Date(Date.now() - 25 * HOUR).toISOString();
const evenOlderUpdatedAt = () => new Date(Date.now() - 30 * HOUR).toISOString();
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

function gistBody(files: Record<string, StoredSnapshot>): Response {
  return jsonResponse({
    files: Object.fromEntries(
      Object.entries(files).map(([platform, snap]) => [
        `${platform}.json`,
        { content: JSON.stringify(snap) },
      ]),
    ),
  });
}

function refreshResponse(
  platform: string,
  snap: StoredSnapshot | null,
  status: RefreshStatus = "refreshed",
): Response {
  const body: RefreshResponse = {
    platform,
    status,
    updated: snap !== null,
    reason: "checked",
    snapshot: snap,
    file_url: null,
  };
  return jsonResponse(body);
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

function storedPlatform(platform: string): { savedAt: number; snapshot: StoredSnapshot } {
  return JSON.parse(window.localStorage.getItem(PLATFORM_PREFIX + platform) as string);
}

function totalSolved(result: { current: DashboardData }, platform: string): number | null | undefined {
  return result.current.states[platform]?.snapshot?.statistics.total_solved;
}

/** Lets every pending promise chain (fetch -> response.json -> state update) drain. */
async function flush(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

// --- Harness -----------------------------------------------------------------

let renderCount = 0;

function useHarness(): DashboardData {
  renderCount += 1;
  return useDashboardData();
}

function renderHarness() {
  return renderHook(useHarness);
}

let fake: FakeFetch;

beforeEach(() => {
  renderCount = 0;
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

describe("compareUpdatedAt", () => {
  it("returns 0 for equal instants formatted differently", () => {
    expect(compareUpdatedAt("2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z")).toBe(0);
    expect(compareUpdatedAt("2026-01-01T00:00:00Z", "2026-01-01T00:00:00.000Z")).toBe(0);
    expect(compareUpdatedAt("2026-01-01T05:30:00+05:30", "2026-01-01T00:00:00.000Z")).toBe(0);
  });

  it("orders distinct timestamps and falls back to string compare when unparseable", () => {
    expect(compareUpdatedAt("2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z")).toBe(-1);
    expect(compareUpdatedAt("2026-01-01T00:00:01Z", "2026-01-01T00:00:00Z")).toBe(1);
    expect(compareUpdatedAt("aaa", "bbb")).toBe(-1);
    expect(compareUpdatedAt("bbb", "aaa")).toBe(1);
  });
});

describe("useDashboardData Gist-first initial load & sync", () => {
  it("12. cold start + valid fresh gist: renders from gist with zero backend calls", async () => {
    const gistSnap = snapshot("leetcode", freshUpdatedAt(), 2);
    fake.autoProfile(() => profilePayload(["leetcode"]));
    fake.autoGist(() => gistBody({ leetcode: gistSnap }));

    const { result } = renderHarness();

    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    expect(totalSolved(result, "leetcode")).toBe(2);

    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));

    expect(totalSolved(result, "leetcode")).toBe(2);
    expect(fake.count("/api/profile")).toBe(1);
    expect(fake.githubCalls()).toBe(1);
    expect(fake.refreshCalls()).toBe(0);
    expect(storedPlatform("leetcode").snapshot.statistics.total_solved).toBe(2);
  });

  it("cold start + expired gist entries: refreshes only expired adapters (<=4 in flight) dynamically", async () => {
    const platforms = ["p1", "p2", "p3", "p4", "p5", "p6"];
    fake.autoProfile(() => profilePayload(platforms));
    fake.autoGist(() =>
      gistBody({
        p1: snapshot("p1", freshUpdatedAt(), 10),
        p2: snapshot("p2", expiredUpdatedAt(), 1),
        p3: snapshot("p3", expiredUpdatedAt(), 1),
        p4: snapshot("p4", expiredUpdatedAt(), 1),
        p5: snapshot("p5", expiredUpdatedAt(), 1),
        p6: snapshot("p6", expiredUpdatedAt(), 1),
      }),
    );
    fake.holdRefresh();

    const { result } = renderHarness();

    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    expect(totalSolved(result, "p1")).toBe(10);
    expect(totalSolved(result, "p2")).toBe(1);

    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));

    await fake.waitForHeld(4, "refresh");
    expect(fake.active.refresh).toBe(4);
    expect(fake.refreshCalls()).toBe(4);

    for (let settled = 0; settled < 5; settled += 1) {
      await fake.waitForHeld(1, "refresh");
      await act(async () => {
        fake.settleNext("refresh", ({ url }) => {
          const platform = platformFromUrl(url);
          return refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 50));
        });
      });
    }

    await waitFor(() =>
      expect(["p2", "p3", "p4", "p5", "p6"].every((p) => totalSolved(result, p) === 50)).toBe(true),
    );

    expect(totalSolved(result, "p1")).toBe(10);
    expect(fake.refreshPlatforms()).not.toContain("p1");
    expect(fake.refreshCalls()).toBe(5);
    expect(fake.maxActive.refresh).toBeLessThanOrEqual(4);
    expect(storedPlatform("p2").snapshot.statistics.total_solved).toBe(50);
    expect(storedPlatform("p1").snapshot.statistics.total_solved).toBe(10);
  });

  it.each<[string, () => Response]>([
    ["network failure", () => { throw new Error("offline"); }],
    ["HTTP 500", () => jsonResponse({ message: "upstream error" }, 500)],
  ])("cold start + gist %s falls back to backend via concurrency pool", async (_label, gistResponder) => {
    const platforms = ["p1", "p2", "p3", "p4", "p5"];
    fake.autoProfile(() => profilePayload(platforms));
    fake.autoGist(gistResponder);
    fake.holdRefresh();

    const { result } = renderHarness();

    await fake.waitForHeld(4, "refresh");
    expect(result.current.phase).toBe("loading");
    expect(fake.active.refresh).toBe(4);
    expect(fake.maxActive.refresh).toBe(4);

    for (let settled = 0; settled < platforms.length; settled += 1) {
      await fake.waitForHeld(1, "refresh");
      await act(async () => {
        fake.settleNext("refresh", ({ url }) => {
          const platform = platformFromUrl(url);
          return refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 77));
        });
      });
    }

    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));

    expect(platforms.every((p) => totalSolved(result, p) === 77)).toBe(true);
    expect(fake.count("/api/profile")).toBe(1);
    expect(fake.refreshCalls()).toBe(5);
    expect(fake.maxActive.refresh).toBeLessThanOrEqual(SYNC_CONCURRENCY);
    expect(storedPlatform("p1").snapshot.statistics.total_solved).toBe(77);
  });

  it("13. warm cache with all adapters within 24h TTL: renders instantly with 0 backend AND 0 gist calls", async () => {
    const cached = snapshot("leetcode", twoHoursAgoUpdatedAt(), 5);
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", cached);

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));

    const snapshotBefore = result.current.states.leetcode.snapshot;
    const cacheBefore = window.localStorage.getItem(PLATFORM_PREFIX + "leetcode");
    const renderBefore = renderCount;

    await flush();

    expect(result.current.states.leetcode.snapshot).toBe(snapshotBefore);
    expect(renderCount).toBe(renderBefore);
    expect(window.localStorage.getItem(PLATFORM_PREFIX + "leetcode")).toBe(cacheBefore);
    expect(fake.githubCalls()).toBe(0);
    expect(fake.refreshCalls()).toBe(0);
    expect(fake.count("/api/profile")).toBe(0);
  });

  it("14. existing expired cache + newer fresh gist: replaces data and updates cache with 0 backend calls", async () => {
    const cached = snapshot("leetcode", expiredUpdatedAt(), 1);
    const gistSnap = snapshot("leetcode", newestUpdatedAt(), 2);
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", cached);
    fake.autoGist(() => gistBody({ leetcode: gistSnap }));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await waitFor(() => expect(totalSolved(result, "leetcode")).toBe(2));

    expect(result.current.states.leetcode.snapshot?.updated_at).toBe(gistSnap.updated_at);
    expect(storedPlatform("leetcode").snapshot.updated_at).toBe(gistSnap.updated_at);
    expect(storedPlatform("leetcode").snapshot.statistics.total_solved).toBe(2);
    expect(fake.githubCalls()).toBe(1);
    expect(fake.refreshCalls()).toBe(0);
  });

  it("15. a cached gist URL means the profile endpoint is never called when refreshing from gist", async () => {
    const cached = snapshot("leetcode", expiredUpdatedAt(), 1);
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", cached);
    fake.autoGist(() => gistBody({ leetcode: snapshot("leetcode", newestUpdatedAt(), 2) }));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await waitFor(() => expect(totalSolved(result, "leetcode")).toBe(2));

    expect(fake.githubCalls()).toBe(1);
    expect(fake.count("/api/profile")).toBe(0);
    expect(fake.refreshCalls()).toBe(0);
  });

  it("16. no cached URL: the profile is fetched once and the URL is cached", async () => {
    fake.autoProfile(() => profilePayload(["leetcode"]));
    fake.autoGist(() => gistBody({ leetcode: snapshot("leetcode", newestUpdatedAt(), 3) }));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await waitFor(() => expect(totalSolved(result, "leetcode")).toBe(3));

    expect(fake.count("/api/profile")).toBe(1);
    expect(fake.refreshCalls()).toBe(0);
    expect(JSON.parse(window.localStorage.getItem(PROFILE_KEY) as string).profile.gist_url).toBe(
      GIST_URL,
    );
  });

  it("17. gist 404: re-queries the profile and retries once with the new URL", async () => {
    const cached = snapshot("leetcode", expiredUpdatedAt(), 1);
    const gistSnap = snapshot("leetcode", newestUpdatedAt(), 2);
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", cached);

    let gistCalls = 0;
    fake.autoGist(() => {
      gistCalls += 1;
      return gistCalls === 1
        ? jsonResponse({ message: "Not Found" }, 404)
        : gistBody({ leetcode: gistSnap });
    });
    fake.autoProfile(() => profilePayload(["leetcode"], GIST_URL_2));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await waitFor(() => expect(totalSolved(result, "leetcode")).toBe(2));

    expect(fake.count("/api/profile")).toBe(1);
    expect(fake.githubCalls()).toBe(2);
    expect(fake.callsIn("github")[0].url).toContain(GIST_ID);
    expect(fake.callsIn("github")[1].url).toContain("gistid456");
    expect(storedPlatform("leetcode").snapshot.statistics.total_solved).toBe(2);
    expect(JSON.parse(window.localStorage.getItem(PROFILE_KEY) as string).profile.gist_url).toBe(
      GIST_URL_2,
    );
  });

  it("Fix 4 (warm expired cache): gist 404 -> null gist_url clears dead profile cache and still refreshes", async () => {
    seedProfile(profilePayload(["leetcode"], GIST_URL));
    seedPlatform("leetcode", snapshot("leetcode", expiredUpdatedAt(), 1));
    fake.autoGist(() => jsonResponse({ message: "Not Found" }, 404));
    fake.autoProfile(() => profilePayload(["leetcode"], null));
    fake.autoRefresh((platform) =>
      refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 88)),
    );

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await waitFor(() => expect(totalSolved(result, "leetcode")).toBe(88));

    expect(fake.count("/api/profile")).toBe(1);
    expect(fake.githubCalls()).toBe(1);
    expect(fake.refreshCalls()).toBe(1);
    expect(JSON.parse(window.localStorage.getItem(PROFILE_KEY) as string).profile.gist_url).toBeNull();
    expect(readProfileCache()).toBeNull();
    expect(storedPlatform("leetcode").snapshot.statistics.total_solved).toBe(88);
  });

  it("Fix 4 (cold start): gist 404 -> null gist_url clears dead profile cache and falls back to backend", async () => {
    seedProfile(profilePayload(["leetcode"], GIST_URL));
    fake.autoGist(() => jsonResponse({ message: "Not Found" }, 404));
    fake.autoProfile(() => profilePayload(["leetcode"], null));
    fake.autoRefresh((platform) =>
      refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 91)),
    );

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));

    expect(totalSolved(result, "leetcode")).toBe(91);
    expect(fake.count("/api/profile")).toBe(1);
    expect(fake.refreshCalls()).toBe(1);
    expect(JSON.parse(window.localStorage.getItem(PROFILE_KEY) as string).profile.gist_url).toBeNull();
    expect(readProfileCache()).toBeNull();
  });

  it.each<[string, () => Response]>([
    ["a network failure", () => { throw new Error("offline"); }],
    ["403", () => jsonResponse({ message: "forbidden" }, 403)],
    ["429", () => jsonResponse({ message: "rate limited" }, 429)],
  ])("18. gist %s keeps local data and never re-queries the profile", async (_label, gistResponder) => {
    const cached = snapshot("leetcode", expiredUpdatedAt(), 7);
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", cached);
    fake.autoGist(gistResponder);

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));

    const before = result.current.states.leetcode.snapshot;
    const cacheBefore = window.localStorage.getItem(PLATFORM_PREFIX + "leetcode");

    await waitFor(() => expect(fake.githubCalls()).toBe(1));
    await flush();

    expect(result.current.states.leetcode.snapshot).toBe(before);
    expect(window.localStorage.getItem(PLATFORM_PREFIX + "leetcode")).toBe(cacheBefore);
    expect(fake.count("/api/profile")).toBe(0);
    expect(fake.refreshCalls()).toBe(0);
  });

  it("19. mixed TTL: gist fetched for expired cache; only still-expired adapters hit backend", async () => {
    seedProfile(profilePayload(["alpha", "beta", "gamma"]));
    seedPlatform("alpha", snapshot("alpha", twoHoursAgoUpdatedAt(), 1));
    seedPlatform("beta", snapshot("beta", expiredUpdatedAt(), 1));
    seedPlatform("gamma", snapshot("gamma", expiredUpdatedAt(), 1));
    const gammaBackend = snapshot("gamma", newestUpdatedAt(), 4);
    fake.autoGist(() =>
      gistBody({
        alpha: snapshot("alpha", newestUpdatedAt(), 2), // newer + fresh -> applied
        beta: snapshot("beta", freshUpdatedAt(), 3), // fresh in gist -> applied, NO backend call
        gamma: snapshot("gamma", expiredUpdatedAt(), 1), // still expired -> backend refresh
        omega: snapshot("omega", newestUpdatedAt(), 9), // not configured -> ignored
      }),
    );
    fake.autoRefresh((platform) => refreshResponse(platform, platform === "gamma" ? gammaBackend : null));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await waitFor(() => expect(totalSolved(result, "alpha")).toBe(2));
    await waitFor(() => expect(totalSolved(result, "beta")).toBe(3));
    await waitFor(() => expect(totalSolved(result, "gamma")).toBe(4));

    expect(result.current.states.omega).toBeUndefined();
    expect(fake.refreshPlatforms()).toEqual(["gamma"]);
    expect(fake.refreshCalls()).toBe(1);
  });

  it("new adapter added (configured list grows): renders cache instantly, fetches gist, rebuilds cache newer-only", async () => {
    const cachedAlpha = snapshot("alpha", freshUpdatedAt(), 10);
    seedPlatform("alpha", cachedAlpha);
    fake.autoProfile(() => profilePayload(["alpha", "beta"]));
    fake.autoGist(() =>
      gistBody({
        alpha: snapshot("alpha", twoHoursAgoUpdatedAt(), 5), // older than cache -> ignored
        beta: snapshot("beta", freshUpdatedAt(), 20), // newly added -> applied + cached
      }),
    );

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    expect(totalSolved(result, "alpha")).toBe(10);

    await waitFor(() => expect(totalSolved(result, "beta")).toBe(20));

    expect(totalSolved(result, "alpha")).toBe(10);
    expect(storedPlatform("alpha").snapshot.statistics.total_solved).toBe(10);
    expect(storedPlatform("beta").snapshot.statistics.total_solved).toBe(20);
    expect(fake.githubCalls()).toBe(1);
    expect(fake.refreshCalls()).toBe(0);
  });

  it("20. all-valid TTL after gist sync (incl. equal-instant skip): zero backend calls", async () => {
    // One hour ago, whole seconds, so the same instant can be written in two formats.
    // (Was a hardcoded 2026-12-09 date, which fell outside the 24h TTL once that day passed.)
    const cachedAlphaTime = new Date(Math.floor((Date.now() - 3_600_000) / 1000) * 1000).toISOString();
    const gistAlphaTime = cachedAlphaTime.replace(".000Z", "Z"); // equal instant, different format
    const cachedAlpha = snapshot("alpha", freshUpdatedAt(), 1);
    cachedAlpha.updated_at = cachedAlphaTime;
    const cachedBeta = snapshot("beta", expiredUpdatedAt(), 1);
    seedProfile(profilePayload(["alpha", "beta"]));
    seedPlatform("alpha", cachedAlpha);
    seedPlatform("beta", cachedBeta);
    fake.autoGist(() => {
      const alphaEqual = snapshot("alpha", gistAlphaTime, 999);
      return gistBody({
        alpha: alphaEqual, // equal instant -> skipped (Fix 2)
        beta: snapshot("beta", newestUpdatedAt(), 4), // newer + fresh -> applied
      });
    });

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    const alphaBefore = result.current.states.alpha.snapshot;
    await waitFor(() => expect(totalSolved(result, "beta")).toBe(4));

    expect(result.current.states.alpha.snapshot).toBe(alphaBefore);
    expect(totalSolved(result, "alpha")).toBe(1);
    expect(fake.refreshCalls()).toBe(0);
    expect(fake.count("/api/profile")).toBe(0);
  });

  it("owner: cold start reads profile.json from the gist, ahead of the backend profile's owner", async () => {
    fake.autoProfile(() => ({
      ...profilePayload(["alpha"]),
      owner: { ...EMPTY_OWNER, name: "From Backend" },
    }));
    fake.autoGist(() =>
      jsonResponse({
        files: {
          "alpha.json": { content: JSON.stringify(snapshot("alpha", freshUpdatedAt(), 1)) },
          "profile.json": { content: JSON.stringify({ ...EMPTY_OWNER, name: "From Gist" }) },
        },
      }),
    );

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));

    expect(result.current.owner?.name).toBe("From Gist");
    expect(result.current.platforms).toEqual(["alpha"]); // profile.json is not a platform
    expect(fake.refreshCalls()).toBe(0);
  });

  it("owner: falls back to the backend profile's owner when the gist has no profile.json", async () => {
    fake.autoProfile(() => ({
      ...profilePayload(["alpha"]),
      owner: { ...EMPTY_OWNER, name: "From Backend" },
    }));
    fake.autoGist(() => gistBody({ alpha: snapshot("alpha", freshUpdatedAt(), 1) }));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));

    expect(result.current.owner?.name).toBe("From Backend");
  });

  it("owner: is null when neither the gist nor the backend has one", async () => {
    fake.autoProfile(() => profilePayload(["alpha"]));
    fake.autoGist(() => gistBody({ alpha: snapshot("alpha", freshUpdatedAt(), 1) }));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));

    expect(result.current.owner).toBeNull();
  });

  it("21. all-expired: every configured platform is queued for a backend refresh", async () => {
    const platforms = ["alpha", "beta", "gamma"];
    seedProfile(profilePayload(platforms));
    for (const platform of platforms) seedPlatform(platform, snapshot(platform, expiredUpdatedAt(), 1));
    fake.autoGist(() => jsonResponse({ files: {} }));
    fake.autoRefresh((platform) => refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 42)));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await waitFor(() =>
      expect(platforms.every((platform) => totalSolved(result, platform) === 42)).toBe(true),
    );

    expect(fake.refreshPlatforms().sort()).toEqual(["alpha", "beta", "gamma"]);
    expect(fake.refreshCalls()).toBe(3);
  });

  it("22. MEASURED: five expired adapters run at most SYNC_CONCURRENCY (4) at once and all complete", async () => {
    expect(SYNC_CONCURRENCY).toBe(4);
    const platforms = ["p1", "p2", "p3", "p4", "p5"];
    seedProfile(profilePayload(platforms));
    for (const platform of platforms) seedPlatform(platform, snapshot(platform, expiredUpdatedAt(), 1));
    fake.autoGist(() => jsonResponse({ files: {} }));
    fake.holdRefresh();

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));

    await fake.waitForHeld(4, "refresh");
    expect(fake.active.refresh).toBe(4);
    expect(fake.refreshCalls()).toBe(4); // the fifth has not started yet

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
    expect(fake.maxActive.refresh).toBe(4);
    expect(fake.maxActive.refresh).toBeLessThanOrEqual(SYNC_CONCURRENCY);
    expect(fake.maxActive.github).toBe(1);
  });

  it("24. a failing backend adapter keeps its previous data while others update", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      seedProfile(profilePayload(["alpha", "beta"]));
      seedPlatform("alpha", snapshot("alpha", expiredUpdatedAt(), 1));
      seedPlatform("beta", snapshot("beta", expiredUpdatedAt(), 1));
      fake.autoGist(() => jsonResponse({ files: {} }));
      fake.autoRefresh((platform) =>
        platform === "alpha"
          ? jsonResponse({ detail: "upstream down" }, 502)
          : refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 2)),
      );

      const { result } = renderHarness();
      await waitFor(() => expect(result.current.phase).toBe("finishing"));
      act(() => result.current.finishLoading());
      await waitFor(() => expect(result.current.phase).toBe("ready"));
      const alphaBefore = result.current.states.alpha.snapshot;

      await waitFor(() => expect(totalSolved(result, "beta")).toBe(2));
      expect(result.current.states.alpha.error).toBeNull();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000);
      });
      await waitFor(() => expect(result.current.states.alpha.error).not.toBeNull());

      expect(result.current.states.alpha.snapshot).toBe(alphaBefore);
      expect(totalSolved(result, "alpha")).toBe(1);
      expect(result.current.states.alpha.refreshing).toBe(false);
      expect(result.current.states.beta.error).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("25. malformed gist JSON retains local data and does not crash", async () => {
    const cached = snapshot("leetcode", expiredUpdatedAt(), 7);
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", cached);
    fake.autoGist(() => jsonResponse("}{ not json at all", 200));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));

    const before = result.current.states.leetcode.snapshot;
    const cacheBefore = window.localStorage.getItem(PLATFORM_PREFIX + "leetcode");

    await waitFor(() => expect(fake.githubCalls()).toBe(1));
    await flush();

    expect(result.current.phase).toBe("ready");
    expect(result.current.states.leetcode.snapshot).toBe(before);
    expect(window.localStorage.getItem(PLATFORM_PREFIX + "leetcode")).toBe(cacheBefore);
    expect(fake.count("/api/profile")).toBe(0);
    expect(fake.refreshCalls()).toBe(0);
  });

  it("26. a stale backend response arriving later never overwrites newer data", async () => {
    const cached = snapshot("leetcode", expiredUpdatedAt(), 1);
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", cached);
    fake.autoGist(() => jsonResponse({ files: {} })); // missing -> expired -> backend refresh
    fake.autoRefresh(() => refreshResponse("leetcode", snapshot("leetcode", evenOlderUpdatedAt(), 9)));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    const before = result.current.states.leetcode.snapshot;

    await waitFor(() => expect(fake.refreshCalls()).toBe(1));
    await flush();

    expect(result.current.states.leetcode.snapshot).toBe(before);
    expect(totalSolved(result, "leetcode")).toBe(1);
    expect(result.current.states.leetcode.refreshing).toBe(false);
    expect(storedPlatform("leetcode").snapshot.statistics.total_solved).toBe(1);
  });

  it("26b. a backend response older than a newer gist snapshot is discarded", async () => {
    const tCached = evenOlderUpdatedAt(); // 30h ago
    const tGist = expiredUpdatedAt(); // 25h ago: newer than cache, still >= 24h TTL so refresh runs
    const tBackend = new Date(Date.now() - 28 * HOUR).toISOString(); // older than the gist snapshot
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", snapshot("leetcode", tCached, 10));
    fake.autoGist(() => gistBody({ leetcode: snapshot("leetcode", tGist, 50) }));
    fake.autoRefresh(() => refreshResponse("leetcode", snapshot("leetcode", tBackend, 25)));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await waitFor(() => expect(totalSolved(result, "leetcode")).toBe(50));
    await waitFor(() => expect(fake.refreshCalls()).toBe(1));
    await flush();

    expect(totalSolved(result, "leetcode")).toBe(50);
    expect(result.current.states.leetcode.snapshot?.updated_at).toBe(tGist);
    expect(storedPlatform("leetcode").snapshot.updated_at).toBe(tGist);
    expect(storedPlatform("leetcode").snapshot.statistics.total_solved).toBe(50);
  });

  it("27. two adapters updating near-simultaneously both persist (no lost cache writes)", async () => {
    seedProfile(profilePayload(["alpha", "beta"]));
    seedPlatform("alpha", snapshot("alpha", expiredUpdatedAt(), 1));
    seedPlatform("beta", snapshot("beta", expiredUpdatedAt(), 1));
    fake.autoGist(() => jsonResponse({ files: {} }));
    fake.holdRefresh();

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await fake.waitForHeld(2, "refresh");

    await act(async () => {
      fake.settlePlatform("alpha", (platform) => refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 11)));
      fake.settlePlatform("beta", (platform) => refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 22)));
    });

    await waitFor(() => expect(totalSolved(result, "alpha")).toBe(11));
    await waitFor(() => expect(totalSolved(result, "beta")).toBe(22));

    expect(storedPlatform("alpha").snapshot.statistics.total_solved).toBe(11);
    expect(storedPlatform("beta").snapshot.statistics.total_solved).toBe(22);
  });

  it("28. reload() supersedes an in-flight background sync (no writes from the old run)", async () => {
    const cached = snapshot("leetcode", expiredUpdatedAt(), 1);
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", cached);
    fake.holdGist();

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await fake.waitForHeld(1, "github");

    await act(async () => {
      await result.current.reload();
    });
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await fake.waitForHeld(2, "github");

    const cacheBefore = storedPlatform("leetcode").snapshot.updated_at;

    // The superseded run's gist resolves first, with newer data that must be ignored.
    await act(async () => {
      fake.settleNext("github", () => gistBody({ leetcode: snapshot("leetcode", newestUpdatedAt(), 99) }));
    });
    await flush();

    expect(totalSolved(result, "leetcode")).toBe(1);
    expect(storedPlatform("leetcode").snapshot.updated_at).toBe(cacheBefore);
    expect(storedPlatform("leetcode").snapshot.statistics.total_solved).toBe(1);

    // The current run's gist then applies normally.
    await act(async () => {
      fake.settleNext("github", () => gistBody({ leetcode: snapshot("leetcode", newestUpdatedAt(), 42) }));
    });
    await waitFor(() => expect(totalSolved(result, "leetcode")).toBe(42));
    expect(storedPlatform("leetcode").snapshot.statistics.total_solved).toBe(42);
  });

  it("28b. reload() supersedes an in-flight backend refresh (old run's late response is ignored)", async () => {
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", snapshot("leetcode", expiredUpdatedAt(), 10));
    fake.holdGist();
    fake.holdRefresh();

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await fake.waitForHeld(1, "github");

    // Run 1's gist has an expired snapshot: it queues a backend refresh that is held.
    await act(async () => {
      fake.settleNext("github", () => gistBody({ leetcode: snapshot("leetcode", expiredUpdatedAt(), 10) }));
    });
    await fake.waitForHeld(1, "refresh");

    // reload() supersedes run 1 while its backend refresh is still in flight.
    await act(async () => {
      await result.current.reload();
    });
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await fake.waitForHeld(1, "github"); // run 2's gist

    await act(async () => {
      fake.settleNext("github", () => gistBody({ leetcode: snapshot("leetcode", newestUpdatedAt(), 42) }));
    });
    await waitFor(() => expect(totalSolved(result, "leetcode")).toBe(42));

    // Run 1's late (even newer) backend response must be ignored.
    await act(async () => {
      fake.settleNext("refresh", ({ url }) => {
        const platform = platformFromUrl(url);
        return refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 999));
      });
    });
    await flush();

    expect(totalSolved(result, "leetcode")).toBe(42);
    expect(result.current.states.leetcode.refreshing).toBe(false);
    expect(storedPlatform("leetcode").snapshot.statistics.total_solved).toBe(42);
  });

  it("Fix 2: backend response with equal instant (different format) is applied rather than discarded", async () => {
    const cached = snapshot("leetcode", "2024-01-01T00:00:00.000Z", 1);
    const backendEqual = snapshot("leetcode", "2024-01-01T00:00:00Z", 9);
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", cached);
    fake.autoGist(() => jsonResponse({ files: {} }));
    fake.autoRefresh(() => refreshResponse("leetcode", backendEqual, "fresh"));

    const { result } = renderHarness();
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await waitFor(() => expect(result.current.states.leetcode.status).toBe("fresh"));

    expect(totalSolved(result, "leetcode")).toBe(9);
  });

  it("honors NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS override in hook TTL check", async () => {
    vi.stubEnv("NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS", "1");
    vi.resetModules();

    const mod = await import("./use-dashboard-data");
    const platformCacheMod = await import("./platform-cache");
    const profileCacheMod = await import("./profile-cache");
    platformCacheMod.clearPlatformCache();
    profileCacheMod.clearProfileCache();

    // 2 hours old is fresh under default 24h TTL, but expired under 1h override.
    seedProfile(profilePayload(["leetcode"]));
    seedPlatform("leetcode", snapshot("leetcode", twoHoursAgoUpdatedAt(), 1));
    fake.autoGist(() => jsonResponse({ files: {} }));
    fake.autoRefresh((platform) =>
      refreshResponse(platform, snapshot(platform, newestUpdatedAt(), 12)),
    );

    const { result } = renderHook(() => mod.useDashboardData());
    await waitFor(() => expect(result.current.phase).toBe("finishing"));
    act(() => result.current.finishLoading());
    await waitFor(() => expect(result.current.phase).toBe("ready"));
    await waitFor(() => expect(result.current.states.leetcode?.snapshot?.statistics.total_solved).toBe(12));

    expect(fake.githubCalls()).toBe(1);
    expect(fake.refreshCalls()).toBe(1);

    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it("cold-start fallback: keeps initial loadErrors when retry fails, removes platform if retry succeeds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let alphaCalls = 0;
      let betaCalls = 0;
      fake.autoProfile(() => profilePayload(["alpha", "beta"], null));
      fake.autoRefresh((platform) => {
        if (platform === "alpha") {
          alphaCalls += 1;
          return alphaCalls === 1
            ? jsonResponse({ detail: "temporary" }, 502)
            : refreshResponse("alpha", snapshot("alpha", newestUpdatedAt(), 15));
        }
        betaCalls += 1;
        return jsonResponse({ detail: `beta fail ${betaCalls}` }, 502);
      });

      const { result } = renderHarness();
      await waitFor(() => expect(result.current.phase).toBe("finishing"));
      expect(result.current.loadErrors).toEqual(["alpha", "beta"]);
      act(() => result.current.finishLoading());
      await waitFor(() => expect(result.current.phase).toBe("ready"));

      const loadErrorsBeforeRetries = result.current.loadErrors;
      expect(loadErrorsBeforeRetries).toEqual(["alpha", "beta"]);

      // alpha retries first (5s) and succeeds -> removed from loadErrors.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000);
      });
      await waitFor(() => expect(totalSolved(result, "alpha")).toBe(15));
      expect(result.current.loadErrors).toEqual(["beta"]);
      expect(result.current.states.alpha.error).toBeNull();

      // beta retries 5s later and fails again -> loadErrors reference is unchanged, card error is set.
      const loadErrorsAfterAlpha = result.current.loadErrors;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000);
      });
      await waitFor(() => expect(result.current.states.beta.error).not.toBeNull());
      expect(result.current.loadErrors).toBe(loadErrorsAfterAlpha);
      expect(result.current.states.beta.refreshing).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });
});
