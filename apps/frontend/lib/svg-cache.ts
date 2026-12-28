import { CACHE_TTL_MS } from "./cache-config";

const STORAGE_KEY = "dpa:svg-cache:v1";

// Snapshot.platform for GFG is "geeksforgeeks", while profile keys use "gfg".
const PLATFORM_KEY_ALIASES: Record<string, string> = {
  geeksforgeeks: "gfg",
};

interface StoredEntry {
  savedAt: number;
  svg: string;
}

const memoryCache = new Map<string, string | null>();
const inflight = new Map<string, Promise<string | null>>();

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

function readStoredEntry(url: string): string | undefined {
  if (CACHE_TTL_MS <= 0) return undefined;
  const store = storage();
  if (!store) return undefined;
  try {
    const raw = store.getItem(STORAGE_KEY);
    if (!raw) return undefined;
    const map = JSON.parse(raw) as Record<string, StoredEntry>;
    const entry = map?.[url];
    if (!entry || typeof entry.svg !== "string" || typeof entry.savedAt !== "number") {
      return undefined;
    }
    if (Date.now() - entry.savedAt >= CACHE_TTL_MS) {
      return undefined;
    }
    return entry.svg;
  } catch {
    return undefined;
  }
}

function writeStoredEntry(url: string, svg: string): void {
  if (CACHE_TTL_MS <= 0) return;
  const store = storage();
  if (!store) return;
  try {
    const raw = store.getItem(STORAGE_KEY);
    const map: Record<string, StoredEntry> = raw ? (JSON.parse(raw) as Record<string, StoredEntry>) : {};
    map[url] = { savedAt: Date.now(), svg };
    store.setItem(STORAGE_KEY, JSON.stringify(map));
  } catch {
    /* quota or blocked storage: caching is best-effort */
  }
}

function normalizeSvg(raw: string): string | null {
  const trimmed = raw.trim();
  if (!/<svg\b[^>]*>[\s\S]*<\/svg>/i.test(trimmed)) return null;
  const cleaned = trimmed.replace(/<script\b[\s\S]*?<\/script>/gi, "");
  if (/<svg\b[^>]*\bxmlns=/i.test(cleaned)) return cleaned;
  return cleaned.replace(/<svg\b/i, '<svg xmlns="http://www.w3.org/2000/svg"');
}

export function iconUrlFor(platform: string, icons?: Record<string, string>): string | undefined {
  if (!icons) return undefined;
  const lower = platform.toLowerCase();
  const alias = PLATFORM_KEY_ALIASES[lower];
  const url = icons[platform] ?? icons[lower] ?? (alias ? icons[alias] : undefined);
  return url && url.trim() ? url.trim() : undefined;
}

/**
 * Returns the cached SVG string, `null` if a fetch already failed this session, or
 * `undefined` if not yet fetched.
 */
export function getCachedSvg(url: string): string | null | undefined {
  if (memoryCache.has(url)) return memoryCache.get(url);
  const stored = readStoredEntry(url);
  if (stored !== undefined) {
    memoryCache.set(url, stored);
    return stored;
  }
  return undefined;
}

export function fetchPlatformSvg(url: string): Promise<string | null> {
  if (!/^https?:\/\//i.test(url)) return Promise.resolve(null);

  const cached = getCachedSvg(url);
  if (cached !== undefined) return Promise.resolve(cached);

  const pending = inflight.get(url);
  if (pending) return pending;

  const request = fetch(url)
    .then(async (response) => {
      if (!response.ok) {
        memoryCache.set(url, null);
        return null;
      }
      const svg = normalizeSvg(await response.text());
      if (svg) writeStoredEntry(url, svg);
      memoryCache.set(url, svg);
      return svg;
    })
    .catch(() => {
      memoryCache.set(url, null);
      return null;
    })
    .finally(() => {
      inflight.delete(url);
    });

  inflight.set(url, request);
  return request;
}

export function clearSvgCache(): void {
  memoryCache.clear();
  inflight.clear();
  try {
    storage()?.removeItem(STORAGE_KEY);
  } catch {
    /* ignore */
  }
}
