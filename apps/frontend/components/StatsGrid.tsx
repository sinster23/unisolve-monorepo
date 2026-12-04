import type { ActivityCalendar, PlatformStatistics } from "@/lib/types";
import { StatCard } from "./StatCard";

export interface StatsGridProps {
  statistics: PlatformStatistics;
  activity: ActivityCalendar | null;
}

/**
 * Chooses useful metrics from the platform response and hides sections a
 * platform does not support, rather than filling the dashboard with dashes.
 */
export function StatsGrid({ statistics, activity }: StatsGridProps) {
  const contest = statistics.contest;

  return (
    <section className="stats-grid" aria-label="Platform statistics">
      <StatCard
        label="Total solved"
        value={statistics.total_solved}
        sublabel="Across all difficulties"
        tone="positive"
      />

      {statistics.total_submissions !== null ? (
        <StatCard label="Submissions" value={statistics.total_submissions} />
      ) : null}

      {statistics.accepted_submissions !== null ? (
        <StatCard label="Accepted" value={statistics.accepted_submissions} />
      ) : null}

      {contest?.rating !== null && contest?.rating !== undefined ? (
        <StatCard label="Contest rating" value={contest.rating} tone="positive" />
      ) : null}

      {contest?.max_rating !== null && contest?.max_rating !== undefined ? (
        <StatCard label="Max rating" value={contest.max_rating} />
      ) : null}

      {contest?.contests_attended !== null && contest?.contests_attended !== undefined ? (
        <StatCard label="Contests" value={contest.contests_attended} />
      ) : null}

      {activity?.current_streak !== null && activity?.current_streak !== undefined ? (
        <StatCard
          label="Current streak"
          value={activity.current_streak}
          sublabel="days"
          tone="positive"
        />
      ) : null}

      {activity?.total_active_days !== null && activity?.total_active_days !== undefined ? (
        <StatCard label="Active days" value={activity.total_active_days} />
      ) : null}
    </section>
  );
}
