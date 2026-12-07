import {
  activeDaySet,
  currentRun,
  deriveDashboardStats,
  longestRun,
  utcDayIndex,
  type DashboardStats,
  type DifficultyMix,
} from "./derived-stats";
import type { ContestStatistics, StoredSnapshot } from "./types";

/** Value of the first tab, which shows every platform combined. */
export const UNIFIED_TAB = "unified";

export interface PlatformLine {
  platform: string;
  stats: DashboardStats;
  contest: ContestStatistics | null;
  updatedAt: string;
}

export interface UnifiedStats {
  /** Combined metrics, in the same shape a single platform uses. */
  stats: DashboardStats;
  /** Total contests across platforms. Ratings are not comparable, so they are not merged. */
  contests: number | null;
  /** One entry per platform that has data, in tab order. */
  lines: PlatformLine[];
  /** Platforms with no data yet. */
  missing: string[];
  /** Newest `updated_at` across platforms. */
  latestUpdate: string | null;
}

function sumKnown(values: Array<number | null>): number | null {
  const known = values.filter((value): value is number => value !== null);
  return known.length > 0 ? known.reduce((total, value) => total + value, 0) : null;
}

function mergeDifficulty(lines: PlatformLine[], solved: number | null): DifficultyMix | null {
  const mixes = lines
    .map((line) => line.stats.difficulty)
    .filter((mix): mix is DifficultyMix => mix !== null);
  if (mixes.length === 0) return null;

  return {
    easy: mixes.reduce((total, mix) => total + mix.easy, 0),
    medium: mixes.reduce((total, mix) => total + mix.medium, 0),
    hard: mixes.reduce((total, mix) => total + mix.hard, 0),
    // Platforms without a split (CodeChef, CSES) land in "Unclassified".
    total: solved,
    counted: false,
  };
}

/**
 * Combines every platform on the client.
 *
 * Counts are added together. Streaks and active days are different: they are measured
 * on the union of all platforms' active days, so a day counts once however many sites
 * you practised on, and a streak survives hopping between platforms.
 */
export function deriveUnifiedStats(
  platforms: string[],
  snapshots: Record<string, StoredSnapshot | null | undefined>,
  nowMs: number = Date.now(),
): UnifiedStats {
  const lines: PlatformLine[] = [];
  const missing: string[] = [];
  const allDays = new Set<number>();
  let daysFromSubmissions = false;

  for (const platform of platforms) {
    const snapshot = snapshots[platform];
    if (!snapshot) {
      missing.push(platform);
      continue;
    }

    lines.push({
      platform,
      stats: deriveDashboardStats(snapshot, nowMs),
      contest: snapshot.statistics.contest,
      updatedAt: snapshot.updated_at,
    });

    const { days, fromSubmissions } = activeDaySet(snapshot);
    for (const day of days) allDays.add(day);
    daysFromSubmissions ||= fromSubmissions;
  }

  const solved = sumKnown(lines.map((line) => line.stats.solved));
  const attempts = sumKnown(lines.map((line) => line.stats.attempts));
  const accepted = sumKnown(lines.map((line) => line.stats.accepted));

  // Hit rate only uses platforms that report both numbers, so one missing count cannot skew it.
  const complete = lines.filter((line) => line.stats.attempts !== null && line.stats.accepted !== null);
  const rateAttempts = complete.reduce((total, line) => total + (line.stats.attempts ?? 0), 0);
  const rateAccepted = complete.reduce((total, line) => total + (line.stats.accepted ?? 0), 0);
  const hitRate = rateAttempts > 0 ? Math.round((rateAccepted / rateAttempts) * 1000) / 10 : null;

  const hasDays = allDays.size > 0;
  const contests = sumKnown(lines.map((line) => line.contest?.contests_attended ?? null));
  const updates = lines.map((line) => line.updatedAt).sort();

  return {
    stats: {
      solved,
      attempts,
      accepted,
      hitRate,
      streakNow: hasDays ? currentRun(allDays, utcDayIndex(nowMs)) : null,
      streakBest: hasDays ? longestRun(allDays) : null,
      activeDays: hasDays ? allDays.size : null,
      daysFromSubmissions,
      difficulty: mergeDifficulty(lines, solved),
    },
    contests,
    lines,
    missing,
    latestUpdate: updates.length > 0 ? updates[updates.length - 1] : null,
  };
}
