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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;

  try {
    response = await fetch(`${API_BASE}${path}`, init);
  } catch {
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

  return (await response.json()) as T;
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
  if (existing) return existing;

  const pending = request<RefreshResponse>(
    `/api/refresh/${encodeURIComponent(platform)}`,
    { method: "POST" },
  )
    .then((response) => ({
      response,
      snapshot: response.snapshot,
      fileUrl: response.file_url,
    }))
    .finally(() => {
      snapshotInflight.delete(key);
    });

  snapshotInflight.set(key, pending);
  return pending;
}

// --- Cache control ----------------------------------------------------------

export { clearProfileCache };
export { clearPlatformCache } from "./platform-cache";