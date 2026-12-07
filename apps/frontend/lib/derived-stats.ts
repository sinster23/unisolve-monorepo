import type { PlatformData } from "./types";

/**
 * Dashboard metrics for one platform.
 *
 * Every value uses what the backend reported when it did, and is calculated
 * from the snapshot's own data (daily activity, submission list, solved
 * problems) when it did not. `null` means the platform gave us nothing to
 * calculate it from, so the UI hides that tile instead of showing a dash.
 */
export interface DashboardStats {
  /** Distinct problems solved. */
  solved: number | null;
  /** Every attempt, any verdict. */
  attempts: number | null;
  /** Attempts that were accepted. */
  accepted: number | null;
  /** accepted / attempts as a percentage, one decimal. */
  hitRate: number | null;
  /** Consecutive active days ending today (or yesterday). */
  streakNow: number | null;
  /** Longest consecutive-day run in the whole history. */
  streakBest: number | null;
  /** Days with at least one submission. */
  activeDays: number | null;
  /** True when day-based values were rebuilt from the submission list. */
  daysFromSubmissions: boolean;
  difficulty: DifficultyMix | null;
}

export interface DifficultyMix {
  easy: number;
  medium: number;
  hard: number;
  /** Total solved, used to show an "unclassified" remainder. */
  total: number | null;
  /** True when the split was counted from solved problems, not reported. */
  counted: boolean;
}

const DAY_MS = 86_400_000;

/** Status strings the platforms use for a passing attempt. */
const ACCEPTED_STATUSES = new Set(["accepted", "correct", "ok", "ac"]);

export function isAcceptedStatus(status: string): boolean {
  return ACCEPTED_STATUSES.has(status.trim().toLowerCase());
}

/** Whole UTC days since the epoch. The backend buckets activity by UTC day. */
export function utcDayIndex(ms: number): number {
  return Math.floor(ms / DAY_MS);
}

function dayIndexFromIsoDate(isoDate: string): number | null {
  const ms = Date.parse(`${isoDate.slice(0, 10)}T00:00:00Z`);
  return Number.isNaN(ms) ? null : utcDayIndex(ms);
}

export function activeDaySet(snapshot: PlatformData): { days: Set<number>; fromSubmissions: boolean } {
  const days = new Set<number>();
  const daily = snapshot.activity?.daily_counts ?? {};

  for (const [isoDate, count] of Object.entries(daily)) {
    if (count <= 0) continue;
    const index = dayIndexFromIsoDate(isoDate);
    if (index !== null) days.add(index);
  }
  if (days.size > 0) return { days, fromSubmissions: false };

  // No calendar (e.g. CSES): rebuild the days from submission timestamps.
  for (const submission of snapshot.recent_submissions) {
    if (!submission.submitted_at) continue;
    const ms = Date.parse(submission.submitted_at);
    if (!Number.isNaN(ms)) days.add(utcDayIndex(ms));
  }
  return { days, fromSubmissions: days.size > 0 };
}

/** Run of consecutive active days ending today, or yesterday if today is still empty. */
export function currentRun(days: Set<number>, today: number): number {
  let day = days.has(today) ? today : today - 1;
  let run = 0;
  while (days.has(day)) {
    run += 1;
    day -= 1;
  }
  return run;
}

export function longestRun(days: Set<number>): number {
  let best = 0;
  let run = 0;
  let previous: number | null = null;
  for (const day of [...days].sort((a, b) => a - b)) {
    run = previous !== null && day === previous + 1 ? run + 1 : 1;
    if (run > best) best = run;
    previous = day;
  }
  return best;
}

function difficultyMix(snapshot: PlatformData, solved: number | null): DifficultyMix | null {
  const stats = snapshot.statistics;
  const reported = [stats.easy_solved, stats.medium_solved, stats.hard_solved];

  if (reported.some((value) => value !== null)) {
    return {
      easy: stats.easy_solved ?? 0,
      medium: stats.medium_solved ?? 0,
      hard: stats.hard_solved ?? 0,
      total: solved,
      counted: false,
    };
  }

  // The platform sent no split, but its solved problems may carry a difficulty.
  let easy = 0;
  let medium = 0;
  let hard = 0;
  for (const problem of snapshot.solved_problems) {
    if (problem.difficulty === "easy") easy += 1;
    else if (problem.difficulty === "medium") medium += 1;
    else if (problem.difficulty === "hard") hard += 1;
  }
  if (easy + medium + hard === 0) return null;

  return { easy, medium, hard, total: solved, counted: true };
}

export function deriveDashboardStats(
  snapshot: PlatformData,
  nowMs: number = Date.now(),
): DashboardStats {
  const stats = snapshot.statistics;

  const solved =
    stats.total_solved ??
    (snapshot.solved_problems.length > 0 ? snapshot.solved_problems.length : null);

  let attempts = stats.total_submissions;
  let accepted = stats.accepted_submissions;
  if ((attempts === null || accepted === null) && snapshot.recent_submissions.length > 0) {
    attempts = snapshot.recent_submissions.length;
    accepted = snapshot.recent_submissions.filter((s) => isAcceptedStatus(s.status)).length;
  }

  const hitRate =
    attempts !== null && accepted !== null && attempts > 0
      ? Math.round((accepted / attempts) * 1000) / 10
      : null;

  const { days, fromSubmissions } = activeDaySet(snapshot);
  const today = utcDayIndex(nowMs);

  const activeDays = snapshot.activity?.total_active_days ?? (days.size > 0 ? days.size : null);
  const streakNow =
    days.size > 0 ? currentRun(days, today) : (snapshot.activity?.current_streak ?? null);
  const streakBest = days.size > 0 ? longestRun(days) : activeDays === 0 ? 0 : null;

  return {
    solved,
    attempts,
    accepted,
    hitRate,
    streakNow,
    streakBest,
    activeDays,
    daysFromSubmissions: fromSubmissions,
    difficulty: difficultyMix(snapshot, solved),
  };
}
