import { formatNumber } from "@/lib/format";
import type { PlatformStatistics } from "@/lib/types";

export interface DifficultyBreakdownProps {
  statistics: PlatformStatistics;
}

interface DifficultySegment {
  key: "easy" | "medium" | "hard" | "unknown";
  label: string;
  value: number;
}

/** Visual solved-problem distribution for platforms that report difficulty. */
export function DifficultyBreakdown({ statistics }: DifficultyBreakdownProps) {
  const values = [
    statistics.easy_solved,
    statistics.medium_solved,
    statistics.hard_solved,
  ];

  // Some platforms do not report a difficulty split at all.
  if (values.every((value) => value === null)) return null;

  const easy = statistics.easy_solved ?? 0;
  const medium = statistics.medium_solved ?? 0;
  const hard = statistics.hard_solved ?? 0;
  const knownTotal = easy + medium + hard;
  const reportedTotal = statistics.total_solved ?? knownTotal;
  const unknown = Math.max(0, reportedTotal - knownTotal);
  const barTotal = Math.max(reportedTotal, knownTotal);

  const segments: DifficultySegment[] = [
    { key: "easy", label: "Easy", value: easy },
    { key: "medium", label: "Medium", value: medium },
    { key: "hard", label: "Hard", value: hard },
  ];

  if (unknown > 0) {
    segments.push({ key: "unknown", label: "Unclassified", value: unknown });
  }

  return (
    <section className="difficulty" aria-labelledby="difficulty-title">
      <div className="difficulty__header">
        <h2 id="difficulty-title">Difficulty breakdown</h2>
        <span>{formatNumber(reportedTotal)} solved</span>
      </div>

      <div
        className="difficulty__bar"
        role="img"
        aria-label={segments
          .map((segment) => `${segment.label}: ${formatNumber(segment.value)}`)
          .join(", ")}
      >
        {barTotal > 0
          ? segments.map((segment) =>
              segment.value > 0 ? (
                <span
                  key={segment.key}
                  className={`difficulty__segment difficulty__segment--${segment.key}`}
                  style={{ width: `${(segment.value / barTotal) * 100}%` }}
                />
              ) : null,
            )
          : null}
      </div>

      <div className="difficulty__legend">
        {segments.map((segment) => (
          <div key={segment.key} className="difficulty__legend-item">
            <span
              className={`difficulty__dot difficulty__dot--${segment.key}`}
              aria-hidden="true"
            />
            <span>{segment.label}</span>
            <strong>{formatNumber(segment.value)}</strong>
          </div>
        ))}
      </div>
    </section>
  );
}
