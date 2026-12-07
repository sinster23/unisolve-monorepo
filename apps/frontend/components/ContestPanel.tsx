import { formatNumber } from "@/lib/format";
import type { ContestStatistics } from "@/lib/types";

interface ArenaTileProps {
  label: string;
  value: number | string;
}

/** A contest tile. Pink-edged and tinted so contests read as a separate "arena". */
function ArenaTile({ label, value }: ArenaTileProps) {
  return (
    <article className="arena-tile">
      <p className="arena-tile__label">{label}</p>
      <p className="arena-tile__value">
        {typeof value === "number" ? formatNumber(value) : value}
      </p>
    </article>
  );
}

function hasContestData(contest: ContestStatistics | null): contest is ContestStatistics {
  return (
    contest !== null &&
    (contest.rating !== null ||
      contest.max_rating !== null ||
      contest.contests_attended !== null ||
      Boolean(contest.rank_title))
  );
}

export interface ContestPanelProps {
  contest: ContestStatistics | null;
}

/** Contest performance for one platform. Renders nothing if the platform has no contests. */
export function ContestPanel({ contest }: ContestPanelProps) {
  if (!hasContestData(contest)) return null;

  return (
    <section className="arena" aria-labelledby="arena-title">
      <div className="arena__header">
        <h2 id="arena-title">Arena</h2>
        <span>contest performance</span>
      </div>

      <div className="arena__grid">
        {contest.rating !== null ? <ArenaTile label="Arena Rating" value={contest.rating} /> : null}
        {contest.max_rating !== null ? (
          <ArenaTile label="Peak Rating" value={contest.max_rating} />
        ) : null}
        {contest.contests_attended !== null ? (
          <ArenaTile label="Battles Fought" value={contest.contests_attended} />
        ) : null}
        {contest.rank_title ? <ArenaTile label="Rank" value={contest.rank_title} /> : null}
      </div>
    </section>
  );
}

export interface ContestRosterProps {
  rows: Array<{ platform: string; contest: ContestStatistics | null }>;
  /** Contests attended, summed over all platforms. */
  totalContests: number | null;
}

/**
 * Contest performance for every platform side by side. Ratings use a different scale on each
 * site, so they are listed per platform and never averaged or added.
 */
export function ContestRoster({ rows, totalContests }: ContestRosterProps) {
  const entries = rows.filter(
    (row): row is { platform: string; contest: ContestStatistics } => hasContestData(row.contest),
  );
  if (entries.length === 0) return null;

  return (
    <section className="arena" aria-labelledby="arena-roster-title">
      <div className="arena__header">
        <h2 id="arena-roster-title">Arena</h2>
        <span>
          {totalContests !== null ? `${formatNumber(totalContests)} battles fought · ` : ""}
          ratings stay per platform
        </span>
      </div>

      <div className="arena__roster">
        {entries.map(({ platform, contest }) => (
          <article key={platform} className="arena-row">
            <h3 className="arena-row__name">{platform}</h3>
            <div className="arena-row__chips">
              {contest.rating !== null ? (
                <span className="arena-chip">
                  Rating <strong>{formatNumber(contest.rating)}</strong>
                </span>
              ) : null}
              {contest.max_rating !== null ? (
                <span className="arena-chip">
                  Peak <strong>{formatNumber(contest.max_rating)}</strong>
                </span>
              ) : null}
              {contest.contests_attended !== null ? (
                <span className="arena-chip">
                  Battles <strong>{formatNumber(contest.contests_attended)}</strong>
                </span>
              ) : null}
              {contest.rank_title ? (
                <span className="arena-chip arena-chip--rank">{contest.rank_title}</span>
              ) : null}
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
