import type { DashboardStats } from "@/lib/derived-stats";
import { StatCard } from "./StatCard";

export interface StatsGridProps {
  stats: DashboardStats;
  /** True on the unified tab, where the numbers span every platform. */
  combined?: boolean;
}

/**
 * Shows each metric either as the platform reported it or as calculated from the
 * snapshot's own data. A tile is hidden only when neither is possible, rather
 * than filling the dashboard with dashes. Contest figures live in the Arena panel.
 */
export function StatsGrid({ stats, combined = false }: StatsGridProps) {
  const dayNote = stats.daysFromSubmissions ? "from tracked submissions" : null;
  const scope = combined ? " · any platform" : "";

  return (
    <section className="stats-grid" aria-label="Platform statistics">
      <StatCard
        label="Problems Conquered"
        value={stats.solved}
        sublabel={combined ? "Summed across platforms" : "Across all difficulties"}
        tone="positive"
      />

      {stats.attempts !== null ? (
        <StatCard label="Shots Fired" value={stats.attempts} sublabel="Every attempt, any verdict" />
      ) : null}

      {stats.accepted !== null ? (
        <StatCard label="Bullseyes" value={stats.accepted} sublabel="Accepted attempts" />
      ) : null}

      {stats.hitRate !== null ? (
        <StatCard
          label="Hit Rate"
          value={stats.hitRate}
          suffix="%"
          sublabel="Bullseyes per shot"
          tone="positive"
        />
      ) : null}

      {stats.streakNow !== null ? (
        <StatCard
          label="On Fire"
          value={stats.streakNow}
          sublabel={`days in a row${scope}${dayNote ? ` · ${dayNote}` : ""}`}
          tone="positive"
        />
      ) : null}

      {stats.streakBest !== null ? (
        <StatCard
          label="Blaze Record"
          value={stats.streakBest}
          sublabel={`best run, in days${scope}${dayNote ? ` · ${dayNote}` : ""}`}
        />
      ) : null}

      {stats.activeDays !== null ? (
        <StatCard
          label="Grind Days"
          value={stats.activeDays}
          sublabel={dayNote ?? (combined ? "days with a submission, counted once" : "days with a submission")}
        />
      ) : null}
    </section>
  );
}
