import { clearProfileCache, readProfileCache, writeProfileCache } from "./profile-cache";
import type { ProfileResponse, RefreshResponse, StoredSnapshot } from "./types";

export const API_BASE = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").replace(/\/$/, "");

/** Backend error codes the UI treats specially. */
export type ApiErrorKind =
  | "unreachable"    // 0: fetch threw (offline, CORS, wrong base URL)
  | "unsupported"    // 404: platform not in the scraper registry
  | "not_configured" // 409: no username/credentials configured for it
  | "upstream"       // 502: scrape or Gist storage failed
  | "server"         // other 5xx
  | "client"         // other 4xx
  | "unknown";       // anything that isn't an HTTP failure

export class ApiError extends Error {
  readonly kind: ApiErrorKind;

  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
    this.kind = ApiError.classify(status);
  }

  private static classify(status: number): ApiErrorKind {
    if (status < 0) return "unknown";
    switch (status) {
      case 0:
        return "unreachable";
      case 404:
        return "unsupported";
      case 409:
        return "not_configured";
      case 502:
        return "upstream";
      default:
        return status >= 500 ? "server" : "client";
    }
  }

  /** Convenience for callers that catch a bare `unknown`. */
  static from(error: unknown): ApiError {
    if (error instanceof ApiError) return error;
    return new ApiError(-1, "Something went wrong.");
  }
}

const RETRY_BACKOFF_MS = 5000;
export const DEFAULT_RETRY_TIMEOUT_SECONDS = 300;

export function parseRetryTimeoutSeconds(raw: string | undefined): number {
  if (raw === undefined || raw.trim() === "") return DEFAULT_RETRY_TIMEOUT_SECONDS;

  const seconds = Number(raw);
  if (!Number.isFinite(seconds) || seconds <= 0) return DEFAULT_RETRY_TIMEOUT_SECONDS;

  return seconds;
}

const RETRY_TIMEOUT_SECONDS = parseRetryTimeoutSeconds(process.env.NEXT_PUBLIC_RETRY_TIMEOUT_SECONDS);
const RETRY_TIMEOUT_MS = RETRY_TIMEOUT_SECONDS * 1000;

interface RetryJob {
  readyAt: number;
  run: () => Promise<void>;
}

let activeInitial = 0;
let draining = false;
let drainTimer: ReturnType<typeof setTimeout> | null = null;
let idleWaiters: Array<() => void> = [];
const retryQueue: RetryJob[] = [];

type InitialProbe = (failed: Promise<boolean>) => void;
let initialProbe: InitialProbe | null = null;
const initialFailedByPromise = new WeakMap<Promise<unknown>, Promise<boolean>>();

function notifyIdleIfReady(): void {
  if (activeInitial > 0) return;
  if (idleWaiters.length > 0) {
    const waiters = idleWaiters;
    idleWaiters = [];
    for (const wake of waiters) wake();
  }
  scheduleDrain();
}

function waitForIdleInitial(): Promise<void> {
  if (activeInitial === 0) return Promise.resolve();
  return new Promise((resolve) => idleWaiters.push(resolve));
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForSettledIdleInitial(): Promise<void> {
  while (activeInitial > 0) {
    await waitForIdleInitial();
    // Yield a macrotask so workers whose initial request just settled can dispatch their next task.
    await delay(0);
  }
}

function scheduleDrain(): void {
  if (draining || retryQueue.length === 0 || activeInitial > 0 || drainTimer !== null) return;
  // Yield one macrotask so concurrent pools can dispatch any waiting initial request before retries start.
  drainTimer = setTimeout(() => {
    drainTimer = null;
    if (activeInitial === 0 && retryQueue.length > 0 && !draining) {
      void drainRetryQueue();
    }
  }, 0);
}

async function drainRetryQueue(): Promise<void> {
  draining = true;
  try {
    while (retryQueue.length > 0) {
      await waitForSettledIdleInitial();
      const next = retryQueue[0];
      if (!next) break;
      const remaining = next.readyAt - Date.now();
      if (remaining > 0) {
        await delay(remaining);
        await waitForSettledIdleInitial();
      }
      const job = retryQueue.shift();
      if (job) await job.run();
    }
  } finally {
    draining = false;
    if (retryQueue.length > 0) scheduleDrain();
  }
}

function retryInit(init?: RequestInit): RequestInit | undefined {
  if (typeof AbortSignal === "undefined" || typeof AbortSignal.timeout !== "function") {
    return init;
  }
  const timeoutSignal = AbortSignal.timeout(RETRY_TIMEOUT_MS);
  const signal =
    init?.signal && typeof AbortSignal.any === "function"
      ? AbortSignal.any([init.signal, timeoutSignal])
      : timeoutSignal;
  return { ...init, signal };
}

function enqueueRetry<T>(path: string, init?: RequestInit): Promise<T> {
  const readyAt = Date.now() + RETRY_BACKOFF_MS;
  return new Promise<T>((resolve, reject) => {
    retryQueue.push({
      readyAt,
      run: () => sendRequest<T>(path, retryInit(init)).then(resolve, reject),
    });
    scheduleDrain();
  });
}

function isTimeoutError(error: unknown, signal?: AbortSignal | null): boolean {
  const nameOf = (value: unknown) =>
    typeof value === "object" && value !== null ? (value as { name?: unknown }).name : undefined;
  return (
    nameOf(error) === "TimeoutError" ||
    (signal?.aborted === true && nameOf(signal.reason) === "TimeoutError")
  );
}

function timeoutApiError(): ApiError {
  return new ApiError(504, `Request timed out after ${RETRY_TIMEOUT_SECONDS}s.`);
}

async function sendRequest<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;

  try {
    response = await fetch(`${API_BASE}${path}`, init);
  } catch (error) {
    if (isTimeoutError(error, init?.signal)) throw timeoutApiError();
    throw new ApiError(0, `Cannot reach the backend at ${API_BASE || "this origin"}.`);
  }

  if (!response.ok) {
    let detail = response.statusText;

    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      // Error body was not JSON. Keep the status text.
    }

    throw new ApiError(response.status, detail);
  }

  try {
    return (await response.json()) as T;
  } catch (error) {
    if (isTimeoutError(error, init?.signal)) throw timeoutApiError();
    throw error;
  }
}

function request<T>(path: string, init?: RequestInit): Promise<T> {
  activeInitial += 1;
  const initial = sendRequest<T>(path, init);
  const initialFailed = initial.then(
    () => false,
    () => true,
  );

  if (initialProbe) {
    initialProbe(initialFailed);
  }

  const pending = initial.then(
    (value) => {
      activeInitial -= 1;
      notifyIdleIfReady();
      return value;
    },
    () => {
      const retried = enqueueRetry<T>(path, init);
      activeInitial -= 1;
      notifyIdleIfReady();
      return retried;
    },
  );
  initialFailedByPromise.set(pending, initialFailed);
  return pending;
}

/**
 * Runs `fn` and resolves once its captured initial `request()` attempts settle
 * if any failed into the retry queue; on initial success (or when none were
 * captured), waits for `fn` to finish.
 */
export async function runInitialStep(fn: () => Promise<void>): Promise<void> {
  const probes: Array<Promise<boolean>> = [];
  const prev = initialProbe;
  initialProbe = (p) => probes.push(p);
  let full: Promise<void>;
  try {
    full = fn();
  } finally {
    initialProbe = prev;
  }

  full.catch(() => {});

  if (probes.length === 0) return full;

  const outcomes = await Promise.all(probes);
  if (outcomes.some(Boolean)) return;
  return full;
}

// --- Profile ---------------------------------------------------------------
// The only cached endpoint. It returns configuration that changes when the
// user edits backend env vars, not scraped data, so a 24h TTL is safe.

export interface ProfileResult {
  profile: ProfileResponse;
  fromCache: boolean;
}

let profileInflight: Promise<ProfileResult> | null = null;

export function getProfile(options: { force?: boolean } = {}): Promise<ProfileResult> {
  if (!options.force) {
    const cached = readProfileCache();
    if (cached) return Promise.resolve({ profile: cached, fromCache: true });
  }

  profileInflight ??= request<ProfileResponse>("/api/profile")
    .then((profile) => {
      writeProfileCache(profile);
      return { profile, fromCache: false };
    })
    .finally(() => {
      profileInflight = null;
    });

  return profileInflight;
}

// --- Platform snapshots -----------------------------------------------------
// This is the raw backend call and is not cached itself. The browser cache for
// snapshots lives in ./platform-cache and is orchestrated by use-dashboard-data,
// which only calls this on a cache miss, an expired entry or a manual refresh.
// The backend still compares the stored Gist snapshot against its own freshness
// window and decides whether to re-scrape.

export interface PlatformSnapshotResult {
  response: RefreshResponse;
  snapshot: StoredSnapshot | null;
  fileUrl: string | null;
}

const snapshotInflight = new Map<string, Promise<PlatformSnapshotResult>>();

/**
 * Asks the backend for one platform's snapshot.
 *
 * Concurrent calls for the same platform share a single request; once it
 * settles the entry is released, so the next call always hits the backend.
 */
export function loadPlatform(platform: string): Promise<PlatformSnapshotResult> {
  const key = platform.trim().toLowerCase();

  const existing = snapshotInflight.get(key);
  if (existing) {
    const initialFailed = initialFailedByPromise.get(existing);
    if (initialFailed && initialProbe) initialProbe(initialFailed);
    return existing;
  }

  const req = request<RefreshResponse>(
    `/api/refresh/${encodeURIComponent(platform)}`,
    { method: "POST" },
  );
  const pending = req
    .then((response) => ({
      response,
      snapshot: response.snapshot,
      fileUrl: response.file_url,
    }))
    .finally(() => {
      snapshotInflight.delete(key);
    });

  const initialFailed = initialFailedByPromise.get(req);
  if (initialFailed) initialFailedByPromise.set(pending, initialFailed);
  snapshotInflight.set(key, pending);
  return pending;
}

// --- Cache control ----------------------------------------------------------

export { clearProfileCache };
export { clearPlatformCache } from "./platform-cache";