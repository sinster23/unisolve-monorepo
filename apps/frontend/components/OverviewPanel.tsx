"use client";

import { formatAbsoluteTime, formatNumber, formatRelativeTime } from "@/lib/format";
import { deriveUnifiedStats } from "@/lib/unified-stats";
import type { PlatformState } from "@/lib/use-dashboard-data";
import { ContestRoster } from "./ContestPanel";
import { DifficultyBreakdown } from "./DifficultyBreakdown";
import { StatsGrid } from "./StatsGrid";

interface OverviewPanelProps {
  platforms: string[];
  states: Record<string, PlatformState>;

  /** Ask the backend to check every platform again. */
  onRefreshAll: () => void;
}

/**
 * The unified tab: every platform combined, calculated here from the snapshots that were
 * already loaded, so it needs no request of its own.
 */
export default function OverviewPanel({ platforms, states, onRefreshAll }: OverviewPanelProps) {
  const snapshots = Object.fromEntries(
    platforms.map((platform) => [platform, states[platform]?.snapshot ?? null]),
  );
  const unified = deriveUnifiedStats(platforms, snapshots);
  const { stats, lines, missing } = unified;

  const refreshing = platforms.some((platform) => states[platform]?.refreshing);

  const unlabelled = lines
    .filter((line) => line.stats.difficulty === null)
    .map((line) => line.platform);
  const hasCodeforces = lines.some((line) => line.platform.toLowerCase() === "codeforces");
  const difficultyNotes = [
    hasCodeforces ? "Codeforces is bucketed by problem rating." : null,
    unlabelled.length > 0
      ? `${unlabelled.join(", ")} ${unlabelled.length === 1 ? "has" : "have"} no difficulty labels, so ${unlabelled.length === 1 ? "its" : "their"} problems show as Unclassified.`
      : null,
  ].filter((note): note is string => note !== null);

  const solvedTotal = stats.solved ?? 0;

  return (
    <article className="platform-panel" aria-busy={refreshing}>
      <header className="dashboard-header">
        <div className="dashboard-header__identity">
          <span className="dashboard-header__platform">All platforms</span>
          <span className="dashboard-header__username">Unified Stats</span>
        </div>
      </header>

      <div className="refresh-bar">
        <div className="refresh-bar__copy">
          <p
            className="refresh-bar__updated"
            title={unified.latestUpdate ? formatAbsoluteTime(unified.latestUpdate) : undefined}
          >
            {lines.length} of {platforms.length} platforms loaded
            {unified.latestUpdate ? ` · latest update ${formatRelativeTime(unified.latestUpdate)}` : ""}
          </p>
        </div>
        <sakuga-button
          className="refresh-bar__button"
          onClick={onRefreshAll}
          disabled={refreshing || undefined}
        >
          {refreshing ? "Checking…" : "Check all for updates"}
        </sakuga-button>
        {refreshing ? <span className="refresh-bar__progress" aria-hidden="true" /> : null}
      </div>

      {missing.length > 0 ? (
        <section className="data-notice" aria-labelledby="overview-missing-title">
          <h2 id="overview-missing-title">Missing platforms</h2>
          <p>No data yet for {missing.join(", ")}. The numbers below leave them out.</p>
        </section>
      ) : null}

      <StatsGrid stats={stats} combined />
      <p className="mute overview__note">
        Counts are added across platforms, so a problem solved on two sites counts twice. Streaks
        and Grind Days use the union of all your active days, so each day counts once.
      </p>

      <ContestRoster
        rows={lines.map((line) => ({ platform: line.platform, contest: line.contest }))}
        totalContests={unified.contests}
      />

      <DifficultyBreakdown
        mix={stats.difficulty}
        note={difficultyNotes.length > 0 ? difficultyNotes.join(" ") : null}
      />

      {lines.length > 0 || missing.length > 0 ? (
        <section className="squad" aria-labelledby="squad-title">
          <div className="squad__header">
            <h2 id="squad-title">Squad Lineup</h2>
            <span>each platform&apos;s share</span>
          </div>

          <div className="squad__grid">
            {lines.map((line) => {
              const solved = line.stats.solved;
              const share = solved !== null && solvedTotal > 0 ? (solved / solvedTotal) * 100 : 0;

              return (
                <article key={line.platform} className="squad-card">
                  <h3 className="squad-card__name">{line.platform}</h3>
                  <p className="squad-card__value">{formatNumber(solved)}</p>
                  <p className="squad-card__meta">
                    {line.stats.hitRate !== null ? `Hit rate ${formatNumber(line.stats.hitRate)}%` : "Hit rate —"}
                    {" · "}
                    {line.stats.streakNow !== null ? `On fire ${formatNumber(line.stats.streakNow)}d` : "On fire —"}
                  </p>
                  <div
                    className="squad-card__bar"
                    role="img"
                    aria-label={`${Math.round(share)}% of all problems conquered`}
                  >
                    <span className="squad-card__fill" style={{ width: `${share}%` }} />
                  </div>
                </article>
              );
            })}

            {missing.map((platform) => (
              <article key={platform} className="squad-card squad-card--empty">
                <h3 className="squad-card__name">{platform}</h3>
                <p className="squad-card__meta">No data yet</p>
              </article>
            ))}
          </div>
        </section>
      ) : null}
    </article>
  );
}
