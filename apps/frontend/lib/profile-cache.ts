import { CACHE_TTL_MS } from "./cache-config";
import type { ProfileResponse } from "./types";

// Browser cache for GET /api/profile so the request does not fire on every visit.
// Only a profile that already has a Gist URL is cached: a null Gist must be re-checked.
// The window is the shared client cache window (NEXT_PUBLIC_CACHE_TTL_MINUTES).
const KEY = "dpa:profile:v1";
const TTL_MS = CACHE_TTL_MS;

interface Entry {
  savedAt: number;
  profile: ProfileResponse;
}

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null; // blocked (private mode, disabled cookies)
  }
}

export function readProfileCache(): ProfileResponse | null {
  const store = storage();
  if (!store) return null;
  try {
    const raw = store.getItem(KEY);
    if (!raw) return null;
    const entry = JSON.parse(raw) as Entry;
    const fresh = Date.now() - entry.savedAt < TTL_MS;
    const cp = entry.profile?.configured_platforms;
    const valid =
      Boolean(entry.profile?.gist_url) &&
      typeof cp === "object" &&
      cp !== null &&
      !Array.isArray(cp);
    if (!fresh || !valid) {
      store.removeItem(KEY);
      return null;
    }
    return entry.profile;
  } catch {
    return null;
  }
}

/**
 * Unconditionally persists the profile (including `gist_url === null`), overwriting any
 * stale or dead cached URL during forced profile refreshes.
 */
export function updateProfileCache(profile: ProfileResponse): void {
  try {
    storage()?.setItem(KEY, JSON.stringify({ savedAt: Date.now(), profile } satisfies Entry));
  } catch {
    /* quota or blocked storage: caching is best-effort */
  }
}

export function writeProfileCache(profile: ProfileResponse): void {
  if (!profile.gist_url || TTL_MS <= 0) return;
  updateProfileCache(profile);
}

export function clearProfileCache(): void {
  try {
    storage()?.removeItem(KEY);
  } catch {
    /* ignore */
  }
}
