import type { DifficultyMix } from "@/lib/derived-stats";
import { formatNumber } from "@/lib/format";

export interface DifficultyBreakdownProps {
  mix: DifficultyMix | null;
  /** Short caveat shown under the bar, e.g. how the split was produced. */
  note?: string | null;
}

interface DifficultySegment {
  key: "easy" | "medium" | "hard" | "unknown";
  label: string;
  value: number;
}

/** Visual solved-problem distribution for platforms that report or imply a difficulty. */
export function DifficultyBreakdown({ mix, note }: DifficultyBreakdownProps) {
  // Some platforms (e.g. CodeChef, CSES) give no difficulty at all.
  if (!mix) return null;

  const { easy, medium, hard } = mix;
  const knownTotal = easy + medium + hard;
  const reportedTotal = mix.total ?? knownTotal;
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
        <h2 id="difficulty-title">Challenge Mix</h2>
        <span>{formatNumber(reportedTotal)} conquered</span>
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

      {note ? <p className="difficulty__note">{note}</p> : null}
    </section>
  );
}
