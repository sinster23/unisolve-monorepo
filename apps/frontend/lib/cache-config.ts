// Client cache window, shared by every browser cache (profile + per-platform snapshots).
//
// Configured with NEXT_PUBLIC_CACHE_TTL_MINUTES in apps/frontend/.env.local:
//   - unset or invalid  -> DEFAULT_TTL_MINUTES
//   - 0                 -> client caching disabled (every page load asks the backend)
//   - any positive number of minutes (decimals allowed, e.g. 0.5 = 30 seconds)
//
// NEXT_PUBLIC_* values are inlined by Next.js when the code is built, so changing it needs
// a dev-server restart, or a new `next build` for the static export.

export const DEFAULT_TTL_MINUTES = 30;

export function parseTtlMinutes(raw: string | undefined): number {
  if (raw === undefined || raw.trim() === "") return DEFAULT_TTL_MINUTES;

  const minutes = Number(raw);
  if (!Number.isFinite(minutes) || minutes < 0) return DEFAULT_TTL_MINUTES;

  return minutes;
}

/** How long a cached entry stays fresh, in milliseconds. 0 means caching is off. */
export const CACHE_TTL_MS = parseTtlMinutes(process.env.NEXT_PUBLIC_CACHE_TTL_MINUTES) * 60_000;
