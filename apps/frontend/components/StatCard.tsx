import { formatNumber } from "@/lib/format";

export type StatCardTone = "default" | "positive" | "muted";

export interface StatCardProps {
  label: string;
  value: number | null | undefined;
  sublabel?: string;
  tone?: StatCardTone;
}

/** A single null-safe metric tile used throughout the dashboard. */
export function StatCard({ label, value, sublabel, tone = "default" }: StatCardProps) {
  return (
    <article className={`stat-card stat-card--${tone}`}>
      <p className="stat-card__label">{label}</p>
      <p className="stat-card__value">{formatNumber(value)}</p>
      {sublabel ? <p className="stat-card__sublabel">{sublabel}</p> : null}
    </article>
  );
}
