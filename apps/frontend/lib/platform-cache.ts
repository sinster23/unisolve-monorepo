import { CACHE_TTL_MS } from "./cache-config";
import type { StoredSnapshot } from "./types";

// Browser cache for one platform's snapshot (the response of POST /api/refresh/{platform}).
//
// Two layers: a module-level Map (instant, lives for the page session) backed by localStorage
// (survives reloads). Entries are keyed per platform, so each one ages out on its own.
// Entries older than the window are kept, but reported as not fresh: the dashboard re-fetches
// them, and falls back to the old copy if that fetch fails.
const PREFIX = "dpa:platform:v1:";

export interface PlatformCacheEntry {
  savedAt: number;
  snapshot: StoredSnapshot;
  fileUrl: string | null;
}

export interface CachedPlatform extends PlatformCacheEntry {
  /** Inside the configured cache window. */
  fresh: boolean;
}

const memory = new Map<string, PlatformCacheEntry>();

const keyOf = (platform: string) => `${PREFIX}${platform.trim().toLowerCase()}`;

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null; // blocked (private mode, disabled cookies)
  }
}

/** Guards against entries written by an older schema, which would crash the dashboard. */
function isEntry(value: unknown): value is PlatformCacheEntry {
  if (typeof value !== "object" || value === null) return false;

  const entry = value as Partial<PlatformCacheEntry>;
  const snapshot = entry.snapshot;

  return (
    typeof entry.savedAt === "number" &&
    typeof snapshot === "object" &&
    snapshot !== null &&
    typeof snapshot.statistics === "object" &&
    snapshot.statistics !== null &&
    typeof snapshot.metadata === "object" &&
    snapshot.metadata !== null &&
    Array.isArray(snapshot.metadata.failed_sections) &&
    Array.isArray(snapshot.metadata.warnings)
  );
}

export function readPlatformCache(platform: string): CachedPlatform | null {
  const key = keyOf(platform);
  let entry = memory.get(key) ?? null;

  if (!entry) {
    const store = storage();
    try {
      const raw = store?.getItem(key);
      if (raw) {
        const parsed: unknown = JSON.parse(raw);
        if (isEntry(parsed)) {
          entry = parsed;
          memory.set(key, parsed);
        } else {
          store?.removeItem(key);
        }
      }
    } catch {
      return null; // corrupt JSON or blocked storage
    }
  }

  if (!entry) return null;

  const age = Date.now() - entry.savedAt;
  const fresh = CACHE_TTL_MS > 0 && age >= 0 && age < CACHE_TTL_MS;

  return { ...entry, fresh };
}

function platformKeysIn(store: Storage): string[] {
  const keys: string[] = [];
  for (let i = 0; i < store.length; i += 1) {
    const key = store.key(i);
    if (key?.startsWith(PREFIX)) keys.push(key);
  }
  return keys;
}

export function writePlatformCache(
  platform: string,
  snapshot: StoredSnapshot,
  fileUrl: string | null,
): void {
  if (CACHE_TTL_MS <= 0) return;

  const key = keyOf(platform);
  const entry: PlatformCacheEntry = { savedAt: Date.now(), snapshot, fileUrl };
  memory.set(key, entry);

  const store = storage();
  if (!store) return;

  const payload = JSON.stringify(entry);

  try {
    store.setItem(key, payload);
  } catch {
    // The storage quota is shared by every platform. Drop the other stored copies (this
    // session still has them in memory) and try once more; otherwise stay memory-only.
    try {
      for (const other of platformKeysIn(store)) {
        if (other !== key) store.removeItem(other);
      }
      store.setItem(key, payload);
    } catch {
      /* caching is best-effort */
    }
  }
}

/** Forget one platform's cached snapshot, or all of them when no platform is given. */
export function clearPlatformCache(platform?: string): void {
  const store = storage();

  if (platform) {
    const key = keyOf(platform);
    memory.delete(key);
    try {
      store?.removeItem(key);
    } catch {
      /* ignore */
    }
    return;
  }

  memory.clear();
  try {
    if (store) for (const key of platformKeysIn(store)) store.removeItem(key);
  } catch {
    /* ignore */
  }
}
