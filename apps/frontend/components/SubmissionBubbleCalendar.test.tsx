// @vitest-environment happy-dom

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { PlatformData } from "@/lib/types";
import { SubmissionBubbleCalendar } from "./SubmissionBubbleCalendar";

function snapshotWithDays(days: Record<string, number>): PlatformData {
  return {
    platform: "leetcode",
    username: "user",
    profile_url: null,
    fetched_at: "2027-01-01T12:00:00Z",
    statistics: {
      total_solved: 1,
      easy_solved: null,
      medium_solved: null,
      hard_solved: null,
      total_submissions: 1,
      accepted_submissions: 1,
      language_stats: {},
      topic_stats: {},
      contest: null,
    },
    solved_problems: [],
    recent_submissions: [],
    activity: {
      active_years: [...new Set(Object.keys(days).map((d) => Number(d.slice(0, 4))))],
      current_streak: 1,
      total_active_days: Object.keys(days).length,
      daily_counts: days,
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

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("SubmissionBubbleCalendar", () => {
  it("keeps full-year viewBox width when a year has only 1 day", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2027-01-01T18:00:00Z"));

    const { rerender } = render(
      <SubmissionBubbleCalendar snapshot={snapshotWithDays({ "2027-01-01": 3 })} title="Coding Activity" />,
    );
    const svg2027 = screen.getByRole("img", { name: /Submission calendar for 2027/i });
    const [, , width2027, height2027] = (svg2027.getAttribute("viewBox") ?? "").split(" ").map(Number);

    rerender(
      <SubmissionBubbleCalendar snapshot={snapshotWithDays({ "2026-06-15": 2 })} title="Coding Activity" />,
    );
    const svg2026 = screen.getByRole("img", { name: /Submission calendar for 2026/i });
    const [, , width2026, height2026] = (svg2026.getAttribute("viewBox") ?? "").split(" ").map(Number);

    expect(width2027).toBeGreaterThan(1100);
    expect(Math.abs(width2027 - width2026)).toBeLessThanOrEqual(32);
    expect(height2027).toBe(height2026);
  });
});
