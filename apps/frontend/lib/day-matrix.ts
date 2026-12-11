import { currentRun, isAcceptedStatus, utcDayIndex } from "./derived-stats";
import type { PlatformData } from "./types";

const DAY_MS = 86_400_000;

/** One active UTC day on the submission calendar. */
export interface DayCell {
  /** YYYY-MM-DD, UTC. */
  date: string;
  /** Submissions that day, any verdict. */
  total: number;
  /** Null when the pass/fail split is not known for this day. */
  accepted: number | null;
  failed: number | null;
  /** True only when every submission of the day was seen with its verdict. */
  splitKnown: boolean;
  /** Last day of the current streak (only set for streaks of 2+ days). */
  isStreakHead: boolean;
  /** Highest-volume day in the history (only set when volume varies). */
  isPeak: boolean;
}

export interface DayMatrix {
  /** Active days only, ascending by date. */
  days: DayCell[];
  /** Years that have at least one active day, ascending. */
  years: number[];
  maxTotal: number;
  /** Active days whose pass/fail split is known. */
  splitDays: number;
  /** Where the per-day volume came from. */
  source: "calendar" | "submissions";
}

function isoDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

function normalizeDateKey(raw: string): string | null {
  const key = raw.slice(0, 10);
  return /^\d{4}-\d{2}-\d{2}$/.test(key) ? key : null;
}

/**
 * Merges the activity calendar (volume per day, no verdicts) with the submission list
 * (verdicts, but possibly only the newest few) into one cell per active day.
 *
 * A day's pass/fail split is only reported when the submission list accounts for every
 * submission the calendar counted that day. Otherwise it stays unknown rather than being
 * guessed, so a half-covered day never shows a misleading pass rate.
 */
export function buildDayMatrix(snapshot: PlatformData, nowMs: number = Date.now()): DayMatrix {
  const seen = new Map<string, { accepted: number; failed: number }>();
  for (const submission of snapshot.recent_submissions) {
    if (!submission.submitted_at) continue;
    const ms = Date.parse(submission.submitted_at);
    if (Number.isNaN(ms)) continue;
    const key = isoDay(ms);
    const entry = seen.get(key) ?? { accepted: 0, failed: 0 };
    if (isAcceptedStatus(submission.status)) entry.accepted += 1;
    else entry.failed += 1;
    seen.set(key, entry);
  }

  const calendar = new Map<string, number>();
  for (const [raw, count] of Object.entries(snapshot.activity?.daily_counts ?? {})) {
    const key = normalizeDateKey(raw);
    if (key && count > 0) calendar.set(key, count);
  }

  const source = calendar.size > 0 ? "calendar" : "submissions";
  const keys = [...new Set([...calendar.keys(), ...seen.keys()])].sort();

  const days: DayCell[] = keys.map((date) => {
    const verdicts = seen.get(date);
    const counted = verdicts ? verdicts.accepted + verdicts.failed : 0;
    const calendarTotal = calendar.get(date) ?? 0;
    const splitKnown = verdicts !== undefined && counted > 0 && counted >= calendarTotal;
    return {
      date,
      total: Math.max(calendarTotal, counted),
      accepted: splitKnown ? verdicts.accepted : null,
      failed: splitKnown ? verdicts.failed : null,
      splitKnown,
      isStreakHead: false,
      isPeak: false,
    };
  });

  let maxTotal = 0;
  for (const day of days) if (day.total > maxTotal) maxTotal = day.total;

  // Peak day: the latest day that reached the maximum volume.
  if (maxTotal >= 2) {
    for (let i = days.length - 1; i >= 0; i -= 1) {
      if (days[i].total === maxTotal) {
        days[i].isPeak = true;
        break;
      }
    }
  }

  // Streak head: the newest day of the run that ends today (or yesterday).
  const dayIndexes = new Set(days.map((day) => Math.floor(Date.parse(`${day.date}T00:00:00Z`) / DAY_MS)));
  const today = utcDayIndex(nowMs);
  const run = currentRun(dayIndexes, today);
  if (run >= 2) {
    const head = dayIndexes.has(today) ? today : today - 1;
    const headDate = isoDay(head * DAY_MS);
    const cell = days.find((day) => day.date === headDate);
    if (cell) cell.isStreakHead = true;
  }

  return {
    days,
    years: [...new Set(days.map((day) => Number(day.date.slice(0, 4))))].sort((a, b) => a - b),
    maxTotal,
    splitDays: days.filter((day) => day.splitKnown).length,
    source,
  };
}
