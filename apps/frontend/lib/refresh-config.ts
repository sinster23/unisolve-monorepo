import type { StoredSnapshot } from "./types";

// Adapter freshness window for Gist-first loading.
//
// Mirrors the backend's private `DATA_REFRESH_INTERVAL_HOURS` setting (default 24 hours).
// Because this frontend builds as a static export, it cannot read backend environment
// variables at runtime; keep `NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS` in sync with the
// backend configuration.
//
// Configured with NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS in apps/frontend/.env.local:
//   - unset, invalid, or <= 0 -> DEFAULT_DATA_REFRESH_INTERVAL_HOURS (24)
//   - any positive finite number of hours (decimals allowed, e.g. 0.5 = 30 minutes)

export const DEFAULT_DATA_REFRESH_INTERVAL_HOURS = 24;

export function parseRefreshIntervalHours(raw: string | undefined): number {
  if (raw === undefined || raw.trim() === "") return DEFAULT_DATA_REFRESH_INTERVAL_HOURS;

  const hours = Number(raw);
  if (!Number.isFinite(hours) || hours <= 0) return DEFAULT_DATA_REFRESH_INTERVAL_HOURS;

  return hours;
}

/** Adapter freshness window in hours (mirrors backend DATA_REFRESH_INTERVAL_HOURS). */
export const DATA_REFRESH_INTERVAL_HOURS = parseRefreshIntervalHours(
  process.env.NEXT_PUBLIC_DATA_REFRESH_INTERVAL_HOURS,
);

/** Adapter TTL in milliseconds. */
export const ADAPTER_TTL_MS = DATA_REFRESH_INTERVAL_HOURS * 3600_000;

/**
 * Returns true when an adapter has no usable snapshot or its `updated_at` timestamp
 * has reached or exceeded `ADAPTER_TTL_MS`. Future timestamps (`age < 0`) are treated
 * as fresh rather than expired.
 */
export function isAdapterExpired(snapshot: StoredSnapshot | null | undefined): boolean {
  if (!snapshot) return true;

  const updatedAtMs = Date.parse(snapshot.updated_at);
  if (Number.isNaN(updatedAtMs)) return true;

  const age = Date.now() - updatedAtMs;
  if (age < 0) return false;

  return age >= ADAPTER_TTL_MS;
}
