import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, clearPlatformCache, clearProfileCache, getProfile, loadPlatform, runInitialStep } from "./api";
import { runWithConcurrency } from "./refresh-queue";
import type { ProfileResponse, RefreshResponse } from "./types";

function deferred<T = void>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

function profilePayload(): ProfileResponse {
  return { gist_id: null, gist_url: null, configured_platforms: { alpha: "icon" } };
}

function refreshPayload(platform: string): RefreshResponse {
  return {
    platform,
    status: "refreshed",
    updated: true,
    reason: "ok",
    snapshot: null,
    file_url: null,
  };
}

beforeEach(() => {
  vi.useFakeTimers();
  clearPlatformCache();
  clearProfileCache();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("api request retry & burst queue", () => {
  it("retries a failed network request once after 5s and resolves seamlessly", async () => {
    let calls = 0;
    vi.stubGlobal("fetch", async () => {
      calls += 1;
      if (calls === 1) throw new TypeError("offline");
      return jsonResponse(profilePayload());
    });

    const promise = getProfile({ force: true });

    await vi.advanceTimersByTimeAsync(4999);
    expect(calls).toBe(1);

    await vi.advanceTimersByTimeAsync(1);
    const result = await promise;
    expect(calls).toBe(2);
    expect(result.profile.configured_platforms).toEqual({ alpha: "icon" });
  });

  it("propagates ApiError when the single retry also fails", async () => {
    let calls = 0;
    vi.stubGlobal("fetch", async () => {
      calls += 1;
      return jsonResponse({ detail: `fail ${calls}` }, 502);
    });

    const promise = loadPlatform("alpha");
    const caught = promise.catch((err) => err);

    await vi.advanceTimersByTimeAsync(5000);
    const error = await caught;
    expect(calls).toBe(2);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(502);
    expect((error as ApiError).message).toBe("fail 2");

    // No second retry even after waiting longer.
    await vi.advanceTimersByTimeAsync(10_000);
    expect(calls).toBe(2);
  });

  it("holds retries until the burst finishes, executes them sequentially 5s apart, and frees waiting tasks", async () => {
    const events: string[] = [];
    const p3Gate = deferred<Response>();
    const counts: Record<string, number> = {};

    vi.stubGlobal("fetch", async (input: string | URL | Request) => {
      const url = String(input);
      const name = url.split("/").pop() as string;
      counts[name] = (counts[name] ?? 0) + 1;
      events.push(`start:${name}#${counts[name]}`);

      if (name === "p3") return p3Gate.promise;
      if (counts[name] === 1) return jsonResponse({ detail: "boom" }, 502);
      return jsonResponse(refreshPayload(name));
    });

    const outcomes: Record<string, string> = {};
    // Pool size 2: p1 and p2 both fail initially; p3 must still start immediately without waiting for retries.
    const pool = runWithConcurrency(
      ["p1", "p2", "p3"].map((name) => () =>
        runInitialStep(async () => {
          const res = await loadPlatform(name);
          outcomes[name] = res.response.platform;
        }),
      ),
      2,
    );

    // Flush microtasks so p1 & p2 fail, free their pool slots, and p3 starts immediately.
    await vi.advanceTimersByTimeAsync(0);
    expect(events).toEqual(["start:p1#1", "start:p2#1", "start:p3#1"]);

    // While p3 is still in flight, even 10s passing must not start p1 or p2 retries.
    await vi.advanceTimersByTimeAsync(10_000);
    expect(events).toEqual(["start:p1#1", "start:p2#1", "start:p3#1"]);

    // Finish the burst (p3 completes): the pool itself resolves right away without waiting for retries.
    p3Gate.resolve(jsonResponse(refreshPayload("p3")));
    await pool;
    expect(outcomes).toEqual({ p3: "p3" });

    // p1 retries after 5s, then p2 retries 5s after p1.
    await vi.advanceTimersByTimeAsync(4999);
    expect(events).toEqual(["start:p1#1", "start:p2#1", "start:p3#1"]);

    await vi.advanceTimersByTimeAsync(1);
    expect(events).toEqual(["start:p1#1", "start:p2#1", "start:p3#1", "start:p1#2"]);
    expect(outcomes.p1).toBe("p1");
    expect(outcomes.p2).toBeUndefined();

    await vi.advanceTimersByTimeAsync(4999);
    expect(events).toEqual(["start:p1#1", "start:p2#1", "start:p3#1", "start:p1#2"]);

    await vi.advanceTimersByTimeAsync(1);
    expect(events).toEqual([
      "start:p1#1",
      "start:p2#1",
      "start:p3#1",
      "start:p1#2",
      "start:p2#2",
    ]);
    expect(outcomes).toEqual({ p1: "p1", p2: "p2", p3: "p3" });
  });

  it("Finding 1: applies 300s default AbortSignal.timeout only on retry and honors NEXT_PUBLIC_RETRY_TIMEOUT_SECONDS", async () => {
    const timeoutSpy = vi.spyOn(AbortSignal, "timeout");
    const signals: Array<AbortSignal | undefined> = [];
    let calls = 0;

    vi.stubGlobal("fetch", async (_input: string | URL | Request, init?: RequestInit) => {
      calls += 1;
      signals.push(init?.signal ?? undefined);
      if (calls === 1) return jsonResponse({ detail: "fail" }, 502);
      return jsonResponse(refreshPayload("alpha"));
    });

    const promise = loadPlatform("alpha");
    await vi.advanceTimersByTimeAsync(5000);
    await promise;

    expect(signals[0]).toBeUndefined();
    expect(signals[1]).toBeInstanceOf(AbortSignal);
    expect(timeoutSpy).toHaveBeenCalledTimes(1);
    expect(timeoutSpy).toHaveBeenCalledWith(300_000);

    // Override via NEXT_PUBLIC_RETRY_TIMEOUT_SECONDS
    timeoutSpy.mockClear();
    vi.stubEnv("NEXT_PUBLIC_RETRY_TIMEOUT_SECONDS", "12");
    vi.resetModules();
    const freshApi = await import("./api");

    let envCalls = 0;
    const envSignals: Array<AbortSignal | undefined> = [];
    vi.stubGlobal("fetch", async (_input: string | URL | Request, init?: RequestInit) => {
      envCalls += 1;
      envSignals.push(init?.signal ?? undefined);
      if (envCalls === 1) return jsonResponse({ detail: "fail" }, 502);
      return jsonResponse(refreshPayload("beta"));
    });

    const envPromise = freshApi.loadPlatform("beta");
    await vi.advanceTimersByTimeAsync(5000);
    await envPromise;

    expect(envSignals[0]).toBeUndefined();
    expect(envSignals[1]).toBeInstanceOf(AbortSignal);
    expect(timeoutSpy).toHaveBeenCalledTimes(1);
    expect(timeoutSpy).toHaveBeenCalledWith(12_000);

    vi.unstubAllEnvs();
    vi.resetModules();
    vi.restoreAllMocks();
  });

  it("Finding 2: joining an in-flight loadPlatform inside runInitialStep still frees the pool slot on initial failure", async () => {
    const p1Gate = deferred<Response>();
    const events: string[] = [];
    let p1Calls = 0;

    vi.stubGlobal("fetch", async (input: string | URL | Request) => {
      const name = String(input).split("/").pop() as string;
      events.push(`fetch:${name}`);
      if (name === "p1") {
        p1Calls += 1;
        return p1Calls === 1 ? p1Gate.promise : jsonResponse(refreshPayload("p1"));
      }
      return jsonResponse(refreshPayload(name));
    });

    // Manual refresh starts p1 first, before the background pool reaches it.
    const manual = loadPlatform("p1");
    await vi.advanceTimersByTimeAsync(0);
    expect(events).toEqual(["fetch:p1"]);

    // Pool size 1 joins p1's in-flight promise, followed by p2.
    const pool = runWithConcurrency(
      ["p1", "p2"].map((name) => () =>
        runInitialStep(async () => {
          await loadPlatform(name);
        }),
      ),
      1,
    );

    await vi.advanceTimersByTimeAsync(0);
    expect(events).toEqual(["fetch:p1"]);

    // p1's initial attempt fails -> slot must free immediately so p2 runs before p1's 5s retry.
    p1Gate.resolve(jsonResponse({ detail: "boom" }, 502));
    await vi.advanceTimersByTimeAsync(0);
    await pool;

    expect(events).toEqual(["fetch:p1", "fetch:p2"]);

    await vi.advanceTimersByTimeAsync(5000);
    await manual;
    expect(events).toEqual(["fetch:p1", "fetch:p2", "fetch:p1"]);
  });

  it("Finding 3: with pool size 1, a retry waits until the next queued initial task finishes before firing", async () => {
    const y1Gate = deferred<Response>();
    const events: string[] = [];
    let xCalls = 0;

    vi.stubGlobal("fetch", async (input: string | URL | Request) => {
      const name = String(input).split("/").pop() as string;
      if (name === "x") {
        xCalls += 1;
        events.push(`x#${xCalls}`);
        return xCalls === 1 ? jsonResponse({ detail: "fail" }, 502) : jsonResponse(refreshPayload("x"));
      }
      events.push(name);
      if (name === "y1") return y1Gate.promise;
      return jsonResponse(refreshPayload(name));
    });

    // x fails -> enter its 5s retry backoff, then start y1+y2 (pool size 1) before the 5s finishes.
    const xPromise = loadPlatform("x");
    await vi.advanceTimersByTimeAsync(4900);
    expect(events).toEqual(["x#1"]);

    const pool = runWithConcurrency(
      ["y1", "y2"].map((name) => () =>
        runInitialStep(async () => {
          await loadPlatform(name);
        }),
      ),
      1,
    );

    // Advance past x's 5s backoff while y1 is still active.
    await vi.advanceTimersByTimeAsync(200);
    expect(events).toEqual(["x#1", "y1"]);

    // When y1 finishes, y2 must be dispatched and finish BEFORE x#2 fires.
    y1Gate.resolve(jsonResponse(refreshPayload("y1")));
    await vi.advanceTimersByTimeAsync(0);
    await pool;
    await xPromise;
    expect(events).toEqual(["x#1", "y1", "y2", "x#2"]);
  });

  it("reports a timeout ApiError when a retry times out in fetch or while reading the body", async () => {
    let fetchTimeoutCalls = 0;
    vi.stubGlobal("fetch", async () => {
      fetchTimeoutCalls += 1;
      if (fetchTimeoutCalls === 1) return jsonResponse({ detail: "fail" }, 502);
      throw new DOMException("The operation was aborted due to timeout", "TimeoutError");
    });

    const p1 = loadPlatform("alpha").catch((err) => err);
    await vi.advanceTimersByTimeAsync(5000);
    const err1 = await p1;
    expect(err1).toBeInstanceOf(ApiError);
    expect((err1 as ApiError).status).toBe(504);
    expect((err1 as ApiError).kind).toBe("server");
    expect((err1 as ApiError).message).toBe("Request timed out after 300s.");

    let bodyTimeoutCalls = 0;
    vi.stubGlobal("fetch", async () => {
      bodyTimeoutCalls += 1;
      if (bodyTimeoutCalls === 1) return jsonResponse({ detail: "fail" }, 502);
      return {
        ok: true,
        status: 200,
        statusText: "OK",
        json: async () => {
          throw new DOMException("The operation was aborted due to timeout", "TimeoutError");
        },
      } as unknown as Response;
    });

    const p2 = loadPlatform("beta").catch((err) => err);
    await vi.advanceTimersByTimeAsync(5000);
    const err2 = await p2;
    expect(err2).toBeInstanceOf(ApiError);
    expect((err2 as ApiError).status).toBe(504);
    expect((err2 as ApiError).kind).toBe("server");
    expect((err2 as ApiError).message).toBe("Request timed out after 300s.");
  });
});
