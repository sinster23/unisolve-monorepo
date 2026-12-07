import { formatNumber } from "@/lib/format";

export type StatCardTone = "default" | "positive" | "muted";

export interface StatCardProps {
  label: string;
  value: number | null | undefined;
  sublabel?: string;
  /** Appended to the formatted value, e.g. "%". */
  suffix?: string;
  tone?: StatCardTone;
}

/** A single null-safe metric tile used throughout the dashboard. */
export function StatCard({ label, value, sublabel, suffix, tone = "default" }: StatCardProps) {
  const hasValue = value !== null && value !== undefined && !Number.isNaN(value);

  return (
    <article className={`stat-card stat-card--${tone}`}>
      <p className="stat-card__label">{label}</p>
      <p className="stat-card__value">
        {formatNumber(value)}
        {hasValue && suffix ? suffix : null}
      </p>
      {sublabel ? <p className="stat-card__sublabel">{sublabel}</p> : null}
    </article>
  );
}
