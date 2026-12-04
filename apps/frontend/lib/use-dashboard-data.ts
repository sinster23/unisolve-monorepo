"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, getProfile, loadPlatform } from "./api";
import { readPlatformCache, writePlatformCache, type CachedPlatform } from "./platform-cache";
import { readProfileCache } from "./profile-cache";
import type { ProfileResponse, RefreshStatus, StoredSnapshot } from "./types";

/**
 * Everything the dashboard shows is loaded before it opens, so tab changes never touch the
 * network.
 *
 *   loading   fetching the profile and any platform that is not in the client cache
 *   finishing every platform is in hand; the loading screen is running its bar out to 100%
 *   ready     the dashboard can be shown (from `finishing`, or straight from a warm cache)
 *   failed    the profile itself could not be loaded
 */
export type DashboardPhase = "loading" | "finishing" | "ready" | "failed";

export interface PlatformState {
  snapshot: StoredSnapshot | null;
  fileUrl: string | null;

  /** Outcome of the last backend check. Null when the data came from the client cache. */
  status: RefreshStatus | null;
  reason: string | null;

  /** Last failure for this platform. An older snapshot may still be present next to it. */
  error: ApiError | null;

  /** A manual "check for updates" is running. */
  refreshing: boolean;
}

export interface LoadProgress {
  done: number;
  total: number;

  /** 0..1 across the whole load: the profile is the first 10%, the platforms share the rest. */
  fraction: number;
}

export interface DashboardData {
  phase: DashboardPhase;
  profile: ProfileResponse | null;
  profileError: ApiError | null;
  platforms: string[];
  states: Record<string, PlatformState>;

  /** Platforms that could not be loaded during the initial load. */
  loadErrors: string[];
  progress: LoadProgress;

  /** Ask the backend to check one platform again (the "Check for updates" button). */
  refresh: (platform: string) => Promise<void>;

  /** Start the whole load again (after the profile failed). */
  reload: () => Promise<void>;

  /** The loading screen calls this once its bar has finished; it moves `finishing` to `ready`. */
  finishLoading: () => void;
}

const PROFILE_SHARE = 0.1;

const EMPTY_STATE: PlatformState = {
  snapshot: null,
  fileUrl: null,
  status: null,
  reason: null,
  error: null,
  refreshing: false,
};

function fromCache(entry: CachedPlatform): PlatformState {
  return { ...EMPTY_STATE, snapshot: entry.snapshot, fileUrl: entry.fileUrl };
}

/** The full set of platform states if every one is cached and fresh, otherwise null. */
function allFromCache(names: string[]): Record<string, PlatformState> | null {
  const states: Record<string, PlatformState> = {};

  for (const name of names) {
    const entry = readPlatformCache(name);
    if (!entry?.fresh) return null;
    states[name] = fromCache(entry);
  }

  return states;
}

/**
 * Resolves one platform: a fresh cache entry wins, otherwise ask the backend and cache the
 * answer. Never throws; a failure becomes part of the returned state. If the backend fails
 * but an older copy exists, that copy is kept so the dashboard still has something to show.
 */
async function resolvePlatform(name: string): Promise<PlatformState> {
  const cached = readPlatformCache(name);
  if (cached?.fresh) return fromCache(cached);

  try {
    const result = await loadPlatform(name);
    if (result.snapshot) writePlatformCache(name, result.snapshot, result.fileUrl);

    return {
      snapshot: result.snapshot,
      fileUrl: result.fileUrl,
      status: result.response.status,
      reason: result.response.reason,
      error: null,
      refreshing: false,
    };
  } catch (error) {
    const failure = ApiError.from(error);
    return cached ? { ...fromCache(cached), error: failure } : { ...EMPTY_STATE, error: failure };
  }
}

export function useDashboardData(): DashboardData {
  const [phase, setPhase] = useState<DashboardPhase>("loading");
  const [profile, setProfile] = useState<ProfileResponse | null>(null);
  const [profileError, setProfileError] = useState<ApiError | null>(null);
  const [states, setStates] = useState<Record<string, PlatformState>>({});
  const [loadErrors, setLoadErrors] = useState<string[]>([]);
  const [progress, setProgress] = useState<LoadProgress>({ done: 0, total: 0, fraction: 0 });

  // Bumped for every load and on unmount, so a superseded load never writes state.
  const runRef = useRef(0);

  const start = useCallback(async () => {
    const run = (runRef.current += 1);
    const isCurrent = () => run === runRef.current;

    setPhase("loading");
    setProfileError(null);
    setLoadErrors([]);
    setProgress({ done: 0, total: 0, fraction: 0 });

    // Warm cache: the profile and every platform are already here and fresh, so there is
    // nothing to wait for. Open the dashboard directly, without the loading screen.
    const cachedProfile = readProfileCache();
    if (cachedProfile) {
      const cachedStates = allFromCache(cachedProfile.configured_platforms);
      if (cachedStates) {
        setProfile(cachedProfile);
        setStates(cachedStates);
        setPhase("ready");
        return;
      }
    }

    // Cold or partly warm cache: load whatever is missing, then show everything at once.
    let loadedProfile: ProfileResponse;
    try {
      loadedProfile = cachedProfile ?? (await getProfile()).profile;
    } catch (error) {
      if (!isCurrent()) return;
      setProfileError(ApiError.from(error));
      setPhase("failed");
      return;
    }
    if (!isCurrent()) return;

    const names = loadedProfile.configured_platforms;
    setProgress({ done: 0, total: names.length, fraction: PROFILE_SHARE });

    const results: Record<string, PlatformState> = {};
    let done = 0;

    await Promise.all(
      names.map(async (name) => {
        results[name] = await resolvePlatform(name);
        done += 1;
        if (isCurrent()) {
          setProgress({
            done,
            total: names.length,
            fraction: PROFILE_SHARE + (1 - PROFILE_SHARE) * (done / names.length),
          });
        }
      }),
    );
    if (!isCurrent()) return;

    // The first successful collection creates the Gist, so a profile loaded before it has no
    // Gist link yet. Look again now so the link (and the profile cache) are up to date.
    if (!loadedProfile.gist_url) {
      try {
        loadedProfile = (await getProfile({ force: true })).profile;
      } catch {
        /* keep the profile we already have */
      }
      if (!isCurrent()) return;
    }

    setProfile(loadedProfile);
    setStates(results);
    setLoadErrors(names.filter((name) => results[name]?.error));
    setPhase("finishing");
  }, []);

  useEffect(() => {
    void start();
    return () => {
      runRef.current += 1;
    };
  }, [start]);

  const finishLoading = useCallback(() => {
    setPhase((current) => (current === "finishing" ? "ready" : current));
  }, []);

  const refresh = useCallback(async (name: string) => {
    setStates((prev) => ({
      ...prev,
      [name]: { ...(prev[name] ?? EMPTY_STATE), refreshing: true, error: null },
    }));

    try {
      const result = await loadPlatform(name);
      if (result.snapshot) writePlatformCache(name, result.snapshot, result.fileUrl);

      setStates((prev) => {
        const before = prev[name] ?? EMPTY_STATE;
        return {
          ...prev,
          [name]: {
            snapshot: result.snapshot ?? before.snapshot,
            fileUrl: result.fileUrl ?? before.fileUrl,
            status: result.response.status,
            reason: result.response.reason,
            error: null,
            refreshing: false,
          },
        };
      });
    } catch (error) {
      const failure = ApiError.from(error);
      setStates((prev) => ({
        ...prev,
        [name]: { ...(prev[name] ?? EMPTY_STATE), refreshing: false, error: failure },
      }));
    }
  }, []);

  return {
    phase,
    profile,
    profileError,
    platforms: profile?.configured_platforms ?? [],
    states,
    loadErrors,
    progress,
    refresh,
    reload: start,
    finishLoading,
  };
}
