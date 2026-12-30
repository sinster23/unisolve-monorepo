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

    // Finish the burst (p3 completes at 10s): the pool resolves right away without waiting for retries.
    // p1 and p2 both failed at t=0, so their 5s backoffs already expired -> p1 retries immediately,
    // and p2 runs sequentially immediately after p1 finishes (no extra 5s wait).
    p3Gate.resolve(jsonResponse(refreshPayload("p3")));
    await pool;
    expect(outcomes).toEqual({ p3: "p3" });

    await vi.advanceTimersByTimeAsync(0);
    expect(events).toEqual([
      "start:p1#1",
      "start:p2#1",
      "start:p3#1",
      "start:p1#2",
      "start:p2#2",
    ]);
    expect(outcomes).toEqual({ p1: "p1", p2: "p2", p3: "p3" });
  });

  it("Example 1: dispatches retry immediately at 8s when backoff expired at 7s before initial burst finished", async () => {
    const events: Array<{ event: string; at: number }> = [];
    const gates = { a: deferred<Response>(), b: deferred<Response>() };
    let aCalls = 0;

    vi.stubGlobal("fetch", async (input: string | URL | Request) => {
      const name = String(input).split("/").pop() as "a" | "b";
      if (name === "a") {
        aCalls += 1;
        events.push({ event: `a#${aCalls}`, at: Date.now() });
        return aCalls === 1 ? gates.a.promise : jsonResponse(refreshPayload("a"));
      }
      events.push({ event: "b#1", at: Date.now() });
      return gates.b.promise;
    });

    const t0 = Date.now();
    const aPromise = loadPlatform("a");
    const bPromise = loadPlatform("b");

    // A fails at t=2s (readyAt = 7s); B stays in flight until t=8s.
    await vi.advanceTimersByTimeAsync(2000);
    gates.a.resolve(jsonResponse({ detail: "fail" }, 502));
    await vi.advanceTimersByTimeAsync(6000);
    expect(events.map((e) => e.event)).toEqual(["a#1", "b#1"]);

    // B finishes at t=8s -> A retries immediately at t=8s (not 8s + 5s).
    gates.b.resolve(jsonResponse(refreshPayload("b")));
    await bPromise;
    await vi.advanceTimersByTimeAsync(0);
    await aPromise;

    expect(events.map((e) => [e.event, e.at - t0])).toEqual([
      ["a#1", 0],
      ["b#1", 0],
      ["a#2", 8000],
    ]);
  });

  it("Example 2: waits only the remaining 3s backoff when initial requests finish at 4s after A failed at 2s", async () => {
    const events: Array<{ event: string; at: number }> = [];
    const gates = { a: deferred<Response>(), b: deferred<Response>() };
    let aCalls = 0;

    vi.stubGlobal("fetch", async (input: string | URL | Request) => {
      const name = String(input).split("/").pop() as "a" | "b";
      if (name === "a") {
        aCalls += 1;
        events.push({ event: `a#${aCalls}`, at: Date.now() });
        return aCalls === 1 ? gates.a.promise : jsonResponse(refreshPayload("a"));
      }
      events.push({ event: "b#1", at: Date.now() });
      return gates.b.promise;
    });

    const t0 = Date.now();
    const aPromise = loadPlatform("a");
    const bPromise = loadPlatform("b");

    await vi.advanceTimersByTimeAsync(2000);
    gates.a.resolve(jsonResponse({ detail: "fail" }, 502));
    await vi.advanceTimersByTimeAsync(2000);
    gates.b.resolve(jsonResponse(refreshPayload("b")));
    await bPromise;

    // At 6999ms (1ms before 7s), A has not retried yet.
    await vi.advanceTimersByTimeAsync(2999);
    expect(events.map((e) => e.event)).toEqual(["a#1", "b#1"]);

    // At 7000ms (2s + 5s), A retries.
    await vi.advanceTimersByTimeAsync(1);
    await aPromise;
    expect(events.map((e) => [e.event, e.at - t0])).toEqual([
      ["a#1", 0],
      ["b#1", 0],
      ["a#2", 7000],
    ]);
  });

  it("Example 3 & sequential guard: second ready retry waits until first executing retry completes, and later backoff is preserved", async () => {
    const retryGates = { a: deferred<Response>(), b: deferred<Response>() };
    const initialGates = { a: deferred<Response>(), b: deferred<Response>(), c: deferred<Response>() };
    const counts: Record<string, number> = {};
    let activeRetries = 0;
    let maxActiveRetries = 0;
    const events: string[] = [];

    vi.stubGlobal("fetch", async (input: string | URL | Request) => {
      const name = String(input).split("/").pop() as "a" | "b" | "c";
      counts[name] = (counts[name] ?? 0) + 1;
      const attempt = counts[name];
      events.push(`${name}#${attempt}`);
      if (attempt === 1) return initialGates[name].promise;

      activeRetries += 1;
      maxActiveRetries = Math.max(maxActiveRetries, activeRetries);
      try {
        return await retryGates[name as "a" | "b"].promise;
      } finally {
        activeRetries -= 1;
      }
    });

    const pA = loadPlatform("a");
    const pB = loadPlatform("b");
    const pC = loadPlatform("c");

    // A fails at t=2s, B fails at t=3s, C finishes at t=8s.
    await vi.advanceTimersByTimeAsync(2000);
    initialGates.a.resolve(jsonResponse({ detail: "fail a" }, 502));
    await vi.advanceTimersByTimeAsync(1000);
    initialGates.b.resolve(jsonResponse({ detail: "fail b" }, 502));
    await vi.advanceTimersByTimeAsync(5000);
    initialGates.c.resolve(jsonResponse(refreshPayload("c")));
    await pC;

    // At t=8s, A retries immediately while B (also ready since 8s) must wait.
    await vi.advanceTimersByTimeAsync(0);
    expect(events).toEqual(["a#1", "b#1", "c#1", "a#2"]);
    expect(activeRetries).toBe(1);

    // Even after 2s with A's retry still in flight, B has not started.
    await vi.advanceTimersByTimeAsync(2000);
    expect(events).toEqual(["a#1", "b#1", "c#1", "a#2"]);

    // Once A's retry completes, B retries immediately without waiting another 5s.
    retryGates.a.resolve(jsonResponse(refreshPayload("a")));
    await pA;
    await vi.advanceTimersByTimeAsync(0);
    expect(events).toEqual(["a#1", "b#1", "c#1", "a#2", "b#2"]);
    expect(maxActiveRetries).toBe(1);

    retryGates.b.resolve(jsonResponse(refreshPayload("b")));
    await pB;

    // Also verify staggered remaining backoff: X fails at 0s, Y fails at 3s, both backoffs un-expired at 3s -> X at 5s, Y at 8s.
    counts.x = 0;
    counts.y = 0;
    const xInit = deferred<Response>();
    const yInit = deferred<Response>();
    const staggered: Array<{ event: string; at: number }> = [];
    const base = Date.now();

    vi.stubGlobal("fetch", async (input: string | URL | Request) => {
      const name = String(input).split("/").pop() as "x" | "y";
      counts[name] = (counts[name] ?? 0) + 1;
      const attempt = counts[name];
      staggered.push({ event: `${name}#${attempt}`, at: Date.now() - base });
      if (attempt === 1) return name === "x" ? xInit.promise : yInit.promise;
      return jsonResponse(refreshPayload(name));
    });

    const px = loadPlatform("x");
    const py = loadPlatform("y");
    xInit.resolve(jsonResponse({ detail: "fail x" }, 502));
    await vi.advanceTimersByTimeAsync(3000);
    yInit.resolve(jsonResponse({ detail: "fail y" }, 502));

    await vi.advanceTimersByTimeAsync(2000);
    await px;
    expect(staggered).toEqual([
      { event: "x#1", at: 0 },
      { event: "y#1", at: 0 },
      { event: "x#2", at: 5000 },
    ]);

    await vi.advanceTimersByTimeAsync(2999);
    expect(staggered).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(1);
    await py;
    expect(staggered).toEqual([
      { event: "x#1", at: 0 },
      { event: "y#1", at: 0 },
      { event: "x#2", at: 5000 },
      { event: "y#2", at: 8000 },
    ]);
  });

  it("handles all initial requests failing (and a failing retry) without blocking pool or running concurrent retries", async () => {
    const counts: Record<string, number> = {};
    const events: string[] = [];

    vi.stubGlobal("fetch", async (input: string | URL | Request) => {
      const name = String(input).split("/").pop() as string;
      counts[name] = (counts[name] ?? 0) + 1;
      events.push(`${name}#${counts[name]}`);
      if (name === "b" && counts[name] === 2) {
        return jsonResponse({ detail: "still broken" }, 502);
      }
      if (counts[name] === 1) return jsonResponse({ detail: "fail" }, 502);
      return jsonResponse(refreshPayload(name));
    });

    const results: Record<string, string> = {};
    const pool = runWithConcurrency(
      ["a", "b", "c"].map((name) => () =>
        runInitialStep(async () => {
          try {
            const res = await loadPlatform(name);
            results[name] = res.response.platform;
          } catch (err) {
            results[name] = `err:${ApiError.from(err).status}`;
          }
        }),
      ),
      2,
    );

    await vi.advanceTimersByTimeAsync(0);
    await pool;
    expect(events).toEqual(["a#1", "b#1", "c#1"]);

    await vi.advanceTimersByTimeAsync(5000);
    expect(events).toEqual(["a#1", "b#1", "c#1", "a#2", "b#2", "c#2"]);
    expect(results).toEqual({ a: "a", b: "err:502", c: "c" });

    // Confirm no extra retry for b.
    await vi.advanceTimersByTimeAsync(10_000);
    expect(events).toEqual(["a#1", "b#1", "c#1", "a#2", "b#2", "c#2"]);
  });

  it("lets new initial requests start during backoff or active retry and pauses subsequent retries until idle", async () => {
    const events: string[] = [];
    const retryAGate = deferred<Response>();
    const newInitialGate = deferred<Response>();
    const counts: Record<string, number> = {};

    vi.stubGlobal("fetch", async (input: string | URL | Request) => {
      const name = String(input).split("/").pop() as string;
      counts[name] = (counts[name] ?? 0) + 1;
      events.push(`${name}#${counts[name]}`);
      if (counts[name] === 1 && (name === "a" || name === "b")) {
        return jsonResponse({ detail: "fail" }, 502);
      }
      if (name === "a") return retryAGate.promise;
      if (name === "fresh") return newInitialGate.promise;
      return jsonResponse(refreshPayload(name));
    });

    const pA = loadPlatform("a");
    const pB = loadPlatform("b");
    await vi.advanceTimersByTimeAsync(5000);
    expect(events).toEqual(["a#1", "b#1", "a#2"]);

    // While a#2 is still executing, a new initial request starts immediately.
    const pFresh = loadPlatform("fresh");
    await vi.advanceTimersByTimeAsync(0);
    expect(events).toEqual(["a#1", "b#1", "a#2", "fresh#1"]);

    // a#2 finishes while fresh#1 is still in flight -> b#2 must wait until fresh#1 completes.
    retryAGate.resolve(jsonResponse(refreshPayload("a")));
    await pA;
    await vi.advanceTimersByTimeAsync(0);
    expect(events).toEqual(["a#1", "b#1", "a#2", "fresh#1"]);

    newInitialGate.resolve(jsonResponse(refreshPayload("fresh")));
    await pFresh;
    await vi.advanceTimersByTimeAsync(0);
    await pB;
    expect(events).toEqual(["a#1", "b#1", "a#2", "fresh#1", "b#2"]);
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
