import { describe, expect, it } from "vitest";
import { buildDayMatrix } from "./day-matrix";
import type { PlatformData, Submission } from "./types";

const NOW = Date.parse("2026-12-10T12:00:00Z");

function submission(id: string, at: string, status: string): Submission {
  return {
    submission_id: id,
    problem_id: null,
    problem_title: `Problem ${id}`,
    problem_url: null,
    submitted_at: at,
    status,
    language: null,
  };
}

function snapshot(overrides: {
  daily?: Record<string, number> | null;
  submissions?: Submission[];
}): PlatformData {
  return {
    platform: "test",
    username: "tester",
    profile_url: null,
    fetched_at: "2026-12-10T12:00:00Z",
    statistics: {
      total_solved: null,
      easy_solved: null,
      medium_solved: null,
      hard_solved: null,
      total_submissions: null,
      accepted_submissions: null,
      language_stats: {},
      topic_stats: {},
      contest: null,
    },
    solved_problems: [],
    recent_submissions: overrides.submissions ?? [],
    activity:
      overrides.daily === null || overrides.daily === undefined
        ? null
        : {
            active_years: [],
            current_streak: null,
            total_active_days: null,
            daily_counts: overrides.daily,
          },
    metadata: {
      auth_status: "not_required",
      solved_problems_status: "complete",
      solved_problems_expected: null,
      failed_sections: [],
      warnings: [],
      is_complete: true,
    },
  };
}

describe("buildDayMatrix", () => {
  it("uses calendar volume and leaves the split unknown without submissions", () => {
    const matrix = buildDayMatrix(snapshot({ daily: { "2026-03-01": 4, "2026-03-02": 0 } }), NOW);

    expect(matrix.source).toBe("calendar");
    expect(matrix.days).toHaveLength(1);
    expect(matrix.days[0]).toMatchObject({
      date: "2026-03-01",
      total: 4,
      accepted: null,
      failed: null,
      splitKnown: false,
    });
    expect(matrix.splitDays).toBe(0);
  });

  it("reports a split only when the submission list covers the whole day", () => {
    const matrix = buildDayMatrix(
      snapshot({
        daily: { "2026-12-08": 5, "2026-12-09": 2 },
        submissions: [
          submission("1", "2026-12-09T10:00:00Z", "Accepted"),
          submission("2", "2026-12-09T09:00:00Z", "Wrong Answer"),
          // Only 1 of the 5 submissions on the 8th is visible: not enough to split.
          submission("3", "2026-12-08T23:00:00Z", "Accepted"),
        ],
      }),
      NOW,
    );

    const [eighth, ninth] = matrix.days;
    expect(eighth).toMatchObject({ date: "2026-12-08", total: 5, splitKnown: false, accepted: null });
    expect(ninth).toMatchObject({
      date: "2026-12-09",
      total: 2,
      splitKnown: true,
      accepted: 1,
      failed: 1,
    });
    expect(matrix.splitDays).toBe(1);
  });

  it("falls back to submission timestamps when there is no calendar", () => {
    const matrix = buildDayMatrix(
      snapshot({
        submissions: [
          submission("1", "2026-12-01T10:00:00Z", "Accepted"),
          submission("2", "2026-12-01T11:00:00Z", "Time Limit Exceeded"),
        ],
      }),
      NOW,
    );

    expect(matrix.source).toBe("submissions");
    expect(matrix.days).toEqual([
      expect.objectContaining({ date: "2026-12-01", total: 2, accepted: 1, failed: 1, splitKnown: true }),
    ]);
  });

  it("trusts the submission list when it shows more than the calendar counted", () => {
    const matrix = buildDayMatrix(
      snapshot({
        daily: { "2026-12-01": 1 },
        submissions: [
          submission("1", "2026-12-01T10:00:00Z", "Accepted"),
          submission("2", "2026-12-01T11:00:00Z", "Accepted"),
        ],
      }),
      NOW,
    );

    expect(matrix.days[0]).toMatchObject({ total: 2, accepted: 2, failed: 0, splitKnown: true });
  });

  it("flags the streak head and the peak day", () => {
    const matrix = buildDayMatrix(
      snapshot({
        daily: { "2026-12-01": 9, "2026-12-08": 1, "2026-12-09": 2, "2026-12-10": 3 },
      }),
      NOW,
    );

    const byDate = Object.fromEntries(matrix.days.map((day) => [day.date, day]));
    expect(byDate["2026-12-10"].isStreakHead).toBe(true);
    expect(byDate["2026-12-09"].isStreakHead).toBe(false);
    expect(byDate["2026-12-01"].isPeak).toBe(true);
    expect(matrix.maxTotal).toBe(9);
  });

  it("does not flag a one-day streak or a flat history", () => {
    const matrix = buildDayMatrix(snapshot({ daily: { "2026-12-10": 1, "2026-11-01": 1 } }), NOW);

    expect(matrix.days.some((day) => day.isStreakHead)).toBe(false);
    expect(matrix.days.some((day) => day.isPeak)).toBe(false);
  });

  it("lists the years that have activity", () => {
    const matrix = buildDayMatrix(
      snapshot({ daily: { "2024-05-05": 1, "2026-01-02": 3, "2026-02-02": 1 } }),
      NOW,
    );

    expect(matrix.years).toEqual([2024, 2026]);
  });
});
