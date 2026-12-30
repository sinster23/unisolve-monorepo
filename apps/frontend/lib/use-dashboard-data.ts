"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, getProfile, loadPlatform, runInitialStep, type ProfileResult } from "./api";
import { CACHE_TTL_MS } from "./cache-config";
import { fetchGistContents, GistSyncError } from "./gist-sync";
import { normalizeOwner } from "./owner";
import { readPlatformCache, writePlatformCache, type CachedPlatform } from "./platform-cache";
import { updateProfileCache } from "./profile-cache";
import { isAdapterExpired } from "./refresh-config";
import { runWithConcurrency, SYNC_CONCURRENCY } from "./refresh-queue";
import type { OwnerProfile, ProfileResponse, RefreshStatus, StoredSnapshot } from "./types";

/**
 * Everything the dashboard shows is loaded before it opens, so tab changes never touch the
 * network.
 *
 *   loading   fetching the profile and initial Gist (or fallback) snapshots on a cold start
 *   finishing initial data is in hand; the loading screen is running its bar out to 100%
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

  /** A manual or background "check for updates" is running. */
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

  /**
   * The owner's public details. Read from the Gist's profile.json when the Gist was loaded,
   * otherwise from the (cached) backend profile. Null when none are configured.
   */
  owner: OwnerProfile | null;
  platforms: string[];
  platformIcons: Record<string, string>;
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

/** Compares two `updated_at` timestamps; equal instants always return 0 regardless of format. */
export function compareUpdatedAt(a: string, b: string): number {
  if (a === b) return 0;
  const timeA = Date.parse(a);
  const timeB = Date.parse(b);
  if (!Number.isNaN(timeA) && !Number.isNaN(timeB)) {
    return timeA === timeB ? 0 : timeA < timeB ? -1 : 1;
  }
  return a < b ? -1 : 1;
}

function appliedTimestampsFrom(states: Record<string, PlatformState>): Record<string, string> {
  const timestamps: Record<string, string> = {};
  for (const [name, state] of Object.entries(states)) {
    if (state.snapshot) timestamps[name] = state.snapshot.updated_at;
  }
  return timestamps;
}

function gistFileUrl(gistUrl: string, platform: string): string {
  return `${gistUrl}#file-${encodeURIComponent(platform)}-json`;
}

function readCachedPlatforms(names: string[]): {
  cachedStates: Record<string, PlatformState>;
  cachedCount: number;
  missing: string[];
} {
  if (CACHE_TTL_MS <= 0) {
    return { cachedStates: {}, cachedCount: 0, missing: [...names] };
  }

  const cachedStates: Record<string, PlatformState> = {};
  const missing: string[] = [];
  let cachedCount = 0;

  for (const name of names) {
    const entry = readPlatformCache(name);
    if (entry) {
      cachedStates[name] = fromCache(entry);
      cachedCount += 1;
    } else {
      missing.push(name);
    }
  }

  return { cachedStates, cachedCount, missing };
}

type GistFetchOutcome =
  | {
      kind: "ok";
      profile: ProfileResponse;
      gistUrl: string;
      snapshots: Record<string, StoredSnapshot>;
      owner: OwnerProfile | null;
    }
  | { kind: "no_gist"; profile: ProfileResponse }
  | { kind: "failed"; profile: ProfileResponse };

/**
 * Fetches Gist snapshots for `initialProfile`, enforcing Case A/B/C/D rules:
 * only a confirmed 404 (`not_found`) triggers a forced `/api/profile` re-fetch and one
 * retry. If the re-fetched profile has `gist_url === null`, the dead cached URL is
 * cleared via `updateProfileCache` so the caller can continue to backend refreshes.
 */
async function resolveGistSnapshots(
  initialProfile: ProfileResponse,
  isCurrent: () => boolean,
  onProfileChange: (next: ProfileResponse) => void,
): Promise<GistFetchOutcome> {
  if (!initialProfile.gist_url) {
    return { kind: "no_gist", profile: initialProfile };
  }

  try {
    const { snapshots, owner } = await fetchGistContents(initialProfile.gist_url);
    return { kind: "ok", profile: initialProfile, gistUrl: initialProfile.gist_url, snapshots, owner };
  } catch (error) {
    if (!isCurrent()) return { kind: "failed", profile: initialProfile };
    if (!(error instanceof GistSyncError) || error.kind !== "not_found") {
      return { kind: "failed", profile: initialProfile };
    }

    let nextProfile = initialProfile;
    try {
      const refreshed = await getProfile({ force: true });
      if (!isCurrent()) return { kind: "failed", profile: initialProfile };

      nextProfile = refreshed.profile;
      onProfileChange(nextProfile);

      if (!nextProfile.gist_url) {
        updateProfileCache(nextProfile);
        return { kind: "no_gist", profile: nextProfile };
      }

      const retry = await fetchGistContents(nextProfile.gist_url);
      return {
        kind: "ok",
        profile: nextProfile,
        gistUrl: nextProfile.gist_url,
        snapshots: retry.snapshots,
        owner: retry.owner,
      };
    } catch {
      return { kind: "failed", profile: nextProfile };
    }
  }
}

export function useDashboardData(): DashboardData {
  const [phase, setPhase] = useState<DashboardPhase>("loading");
  const [profile, setProfile] = useState<ProfileResponse | null>(null);
  const [profileError, setProfileError] = useState<ApiError | null>(null);
  const [gistOwner, setGistOwner] = useState<OwnerProfile | null>(null);
  const [states, setStates] = useState<Record<string, PlatformState>>({});
  const [loadErrors, setLoadErrors] = useState<string[]>([]);
  const [progress, setProgress] = useState<LoadProgress>({ done: 0, total: 0, fraction: 0 });

  // Bumped for every load and on unmount, so a superseded load never writes state.
  const runRef = useRef(0);
  const phaseRef = useRef<DashboardPhase>("loading");
  const lastAppliedRef = useRef<Record<string, string>>({});

  const updatePhase = useCallback((next: DashboardPhase) => {
    phaseRef.current = next;
    setPhase(next);
  }, []);

  const updateProfile = useCallback((next: ProfileResponse | null) => {
    setProfile(next);
  }, []);

  const applySnapshot = useCallback(
    (
      name: string,
      snapshot: StoredSnapshot | null,
      fileUrl: string | null,
      options: {
        allowEqual: boolean;
        status: RefreshStatus | null;
        reason: string | null;
        clearRefreshing?: boolean;
      },
    ) => {
      const currentApplied = lastAppliedRef.current[name];
      const isStale =
        snapshot !== null &&
        currentApplied !== undefined &&
        (options.allowEqual
          ? compareUpdatedAt(snapshot.updated_at, currentApplied) < 0
          : compareUpdatedAt(snapshot.updated_at, currentApplied) <= 0);

      if (isStale) {
        if (options.clearRefreshing) {
          setStates((prev) => ({
            ...prev,
            [name]: { ...(prev[name] ?? EMPTY_STATE), refreshing: false },
          }));
        }
        return;
      }

      if (snapshot) {
        lastAppliedRef.current[name] = snapshot.updated_at;
        writePlatformCache(name, snapshot, fileUrl);
      }

      setStates((prev) => {
        const before = prev[name] ?? EMPTY_STATE;
        return {
          ...prev,
          [name]: {
            snapshot: snapshot ?? before.snapshot,
            fileUrl: fileUrl ?? before.fileUrl,
            status: options.status,
            reason: options.reason,
            error: null,
            refreshing: options.clearRefreshing ? false : before.refreshing,
          },
        };
      });
    },
    [],
  );

  const refreshForRun = useCallback(
    async (name: string, run: number) => {
      if (run !== runRef.current) return;
      setStates((prev) => ({
        ...prev,
        [name]: { ...(prev[name] ?? EMPTY_STATE), refreshing: true, error: null },
      }));

      try {
        const result = await loadPlatform(name);
        if (run !== runRef.current) return;

        applySnapshot(name, result.snapshot, result.fileUrl, {
          allowEqual: true,
          status: result.response.status,
          reason: result.response.reason,
          clearRefreshing: true,
        });
      } catch (error) {
        if (run !== runRef.current) return;
        const failure = ApiError.from(error);
        setStates((prev) => ({
          ...prev,
          [name]: { ...(prev[name] ?? EMPTY_STATE), refreshing: false, error: failure },
        }));
      }
    },
    [applySnapshot],
  );

  const refresh = useCallback(
    (name: string) => refreshForRun(name, runRef.current),
    [refreshForRun],
  );

  const applyGistSnapshotsFor = useCallback(
    (
      names: string[],
      gistUrl: string,
      gistSnapshots: Record<string, StoredSnapshot>,
      initialStates?: Record<string, PlatformState>,
    ): { appliedCount: number; selectedSnapshots: Record<string, StoredSnapshot | undefined> } => {
      const selectedSnapshots: Record<string, StoredSnapshot | undefined> = {};
      let appliedCount = 0;

      for (const name of names) {
        const baseline = initialStates?.[name]?.snapshot ?? undefined;
        selectedSnapshots[name] = baseline;

        const gistSnapshot = Object.hasOwn(gistSnapshots, name) ? gistSnapshots[name] : undefined;
        if (!gistSnapshot) continue;

        appliedCount += 1;
        if (!baseline || compareUpdatedAt(gistSnapshot.updated_at, baseline.updated_at) > 0) {
          selectedSnapshots[name] = gistSnapshot;
        }
        applySnapshot(name, gistSnapshot, gistFileUrl(gistUrl, name), {
          allowEqual: false,
          status: null,
          reason: null,
        });
      }

      return { appliedCount, selectedSnapshots };
    },
    [applySnapshot],
  );

  const refreshPool = useCallback(
    async (names: string[], run: number, isCurrent: () => boolean) => {
      if (names.length === 0) return;
      await runWithConcurrency(
        names.map((name) => () =>
          runInitialStep(async () => {
            if (!isCurrent()) return;
            await refreshForRun(name, run);
          }),
        ),
        SYNC_CONCURRENCY,
      );
    },
    [refreshForRun],
  );

  const start = useCallback(async () => {
    const run = (runRef.current += 1);
    const isCurrent = () => run === runRef.current && phaseRef.current !== "failed";

    updatePhase("loading");
    setProfileError(null);
    setLoadErrors([]);
    setProgress({ done: 0, total: 0, fraction: 0 });
    lastAppliedRef.current = {};

    let profileResult: ProfileResult;
    try {
      profileResult = await getProfile();
    } catch (error) {
      if (run !== runRef.current) return;
      setProfileError(ApiError.from(error));
      updatePhase("failed");
      return;
    }
    if (!isCurrent()) return;

    let activeProfile = profileResult.profile;
    const names = Object.keys(activeProfile.configured_platforms);

    if (names.length === 0) {
      updateProfile(activeProfile);
      setStates({});
      updatePhase(profileResult.fromCache ? "ready" : "finishing");
      return;
    }

    const { cachedStates, cachedCount, missing } = readCachedPlatforms(names);

    if (cachedCount > 0) {
      // Warm start: populate from cache immediately, then show loading screen for min 3s.
      lastAppliedRef.current = appliedTimestampsFrom(cachedStates);
      updateProfile(activeProfile);
      setStates(cachedStates);
      updatePhase("finishing"); // Show loading screen; finishLoading() will move to "ready" after 3s gate.

      const cachedExpired = names.filter((name) => isAdapterExpired(cachedStates[name]?.snapshot));
      if (missing.length === 0 && cachedExpired.length === 0) {
        // Nothing to refresh in background; loading screen will just run its 3s minimum.
        return;
      }

      // Run Gist reconciliation and any still-expired backend refreshes in the background
      // so warm cache rendering and reload() never block on network calls.
      void (async () => {
        const gistResult = await resolveGistSnapshots(activeProfile, isCurrent, updateProfile);
        if (!isCurrent()) return;
        if (gistResult.kind === "ok") setGistOwner(gistResult.owner);
        const targetNames = Object.keys(gistResult.profile.configured_platforms);

        if (gistResult.kind === "failed") {
          // Keep local cached data; only fetch adapters that have no local data at all.
          const uncached = targetNames.filter((name) => !cachedStates[name]?.snapshot);
          await refreshPool(uncached, run, isCurrent);
          return;
        }

        let selectedSnapshots: Record<string, StoredSnapshot | undefined>;
        if (gistResult.kind === "ok") {
          ({ selectedSnapshots } = applyGistSnapshotsFor(
            targetNames,
            gistResult.gistUrl,
            gistResult.snapshots,
            cachedStates,
          ));
        } else {
          selectedSnapshots = Object.fromEntries(
            targetNames.map((name) => [name, cachedStates[name]?.snapshot ?? undefined]),
          );
        }

        const toRefresh = targetNames.filter((name) => isAdapterExpired(selectedSnapshots[name]));
        await refreshPool(toRefresh, run, isCurrent);
      })();
      return;
    }

    // --- Cold Start (no cache) -----------------------------------------------
    setProgress({ done: 0, total: names.length, fraction: PROFILE_SHARE });

    const gistResult = await resolveGistSnapshots(activeProfile, isCurrent, updateProfile);
    if (!isCurrent()) return;
    activeProfile = gistResult.profile;
    if (gistResult.kind === "ok") setGistOwner(gistResult.owner);
    const targetNames = Object.keys(activeProfile.configured_platforms);
    updateProfile(activeProfile);

    if (targetNames.length === 0) {
      setStates({});
      setProgress({ done: 0, total: 0, fraction: 1 });
      updatePhase("finishing");
      return;
    }

    if (gistResult.kind === "ok") {
      const { appliedCount, selectedSnapshots } = applyGistSnapshotsFor(
        targetNames,
        gistResult.gistUrl,
        gistResult.snapshots,
      );
      const expired = targetNames.filter((name) => isAdapterExpired(selectedSnapshots[name]));

      if (appliedCount > 0 || expired.length === 0) {
        setProgress({ done: targetNames.length, total: targetNames.length, fraction: 1 });
        setLoadErrors([]);
        updatePhase("finishing");

        if (expired.length > 0) {
          void refreshPool(expired, run, isCurrent);
        }
        return;
      }
    }

    // Backend fallback (Gist unreachable, 404->null-URL, no Gist URL, or empty Gist):
    // fetch configured platforms via the bounded concurrency pool with load progress.
    setProgress({ done: 0, total: targetNames.length, fraction: PROFILE_SHARE });
    let done = 0;
    const failedPlatforms: string[] = [];

    await runWithConcurrency(
      targetNames.map((name) => async () => {
        let settled = false;
        await runInitialStep(async () => {
          if (!isCurrent()) {
            settled = true;
            return;
          }
          setStates((prev) => ({
            ...prev,
            [name]: { ...(prev[name] ?? EMPTY_STATE), refreshing: true, error: null },
          }));
          try {
            const result = await loadPlatform(name);
            settled = true;
            if (!isCurrent()) return;

            applySnapshot(name, result.snapshot, result.fileUrl, {
              allowEqual: true,
              status: result.response.status,
              reason: result.response.reason,
              clearRefreshing: true,
            });
            setLoadErrors((prev) => (prev.includes(name) ? prev.filter((item) => item !== name) : prev));
          } catch (error) {
            settled = true;
            if (!isCurrent()) return;
            if (!failedPlatforms.includes(name)) failedPlatforms.push(name);
            const failure = ApiError.from(error);
            setStates((prev) => ({
              ...prev,
              [name]: { ...(prev[name] ?? EMPTY_STATE), refreshing: false, error: failure },
            }));
          } finally {
            if (isCurrent()) {
              done += 1;
              setProgress({
                done,
                total: targetNames.length,
                fraction: PROFILE_SHARE + (1 - PROFILE_SHARE) * (done / targetNames.length),
              });
            }
          }
        });
        // Initial attempt failed and is queued for retry: keep it in the initial error toast.
        if (!settled && isCurrent() && !failedPlatforms.includes(name)) {
          failedPlatforms.push(name);
        }
      }),
      SYNC_CONCURRENCY,
    );

    if (!isCurrent()) return;
    setLoadErrors(failedPlatforms);
    updatePhase("finishing");
  }, [applyGistSnapshotsFor, applySnapshot, refreshPool, updatePhase, updateProfile]);

  useEffect(() => {
    phaseRef.current = phase;
  }, [phase]);

  useEffect(() => {
    void start();
    return () => {
      runRef.current += 1;
    };
  }, [start]);

  const finishLoading = useCallback(() => {
    setPhase((current) => (current === "finishing" ? "ready" : current));
  }, []);

  // The Gist's profile.json is the source of truth; the backend profile is the fallback.
  const owner = useMemo(
    () => gistOwner ?? normalizeOwner(profile?.owner),
    [gistOwner, profile],
  );

  const platformIcons = useMemo(() => profile?.configured_platforms ?? {}, [profile]);
  const platforms = useMemo(() => Object.keys(platformIcons), [platformIcons]);

  return {
    phase,
    profile,
    profileError,
    owner,
    platforms,
    platformIcons,
    states,
    loadErrors,
    progress,
    refresh,
    reload: start,
    finishLoading,
  };
}
