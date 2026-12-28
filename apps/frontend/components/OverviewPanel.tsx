"use client";

import { fallbackAnalyticsFor } from "@/lib/fallback-analytics-cache";
import { withFallbackAnalytics } from "@/lib/fallback-analytics";
import { firstAcceptedView } from "@/lib/first-accepted";
import { formatAbsoluteTime, formatNumber, formatRelativeTime } from "@/lib/format";
import { mergeActivity } from "@/lib/unified-calendar";
import {
  languageShares,
  mergeLanguages,
  mergeTopics,
  recentActivity,
} from "@/lib/unified-analytics";
import { deriveUnifiedStats } from "@/lib/unified-stats";
import {
  useBackgroundLanguageGrouping,
  useBackgroundTopicGrouping,
} from "@/lib/use-background-grouping";
import type { PlatformState } from "@/lib/use-dashboard-data";
import { LanguagesCard, TopicsCard } from "./AnalyticsCards";
import { ContestRoster } from "./ContestPanel";
import { DifficultyBreakdown } from "./DifficultyBreakdown";
import { RecentActivity } from "./RecentActivity";
import { StatsGrid } from "./StatsGrid";
import { SubmissionBubbleCalendar } from "./SubmissionBubbleCalendar";

interface OverviewPanelProps {
  platforms: string[];
  platformIcons?: Record<string, string>;
  states: Record<string, PlatformState>;

  /** Ask the backend to check every platform again. */
  onRefreshAll: () => void;

  /** Open the full Submissions page. */
  onOpenSubmissions?: () => void;
}

/**
 * The unified tab: every platform combined, calculated here from the snapshots that were
 * already loaded, so it needs no request of its own.
 */
export default function OverviewPanel({
  platforms,
  platformIcons,
  states,
  onRefreshAll,
  onOpenSubmissions,
}: OverviewPanelProps) {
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
  const hasAtcoder = lines.some((line) => line.platform.toLowerCase() === "atcoder");
  const hasDmoj = lines.some((line) => line.platform.toLowerCase() === "dmoj");
  const difficultyNotes = [
    hasCodeforces ? "Codeforces is bucketed by problem rating." : null,
    hasAtcoder ? "AtCoder is bucketed by estimated difficulty." : null,
    hasDmoj ? "DMOJ is bucketed by problem points." : null,
    unlabelled.length > 0
      ? `${unlabelled.join(", ")} ${unlabelled.length === 1 ? "has" : "have"} no difficulty labels, so ${unlabelled.length === 1 ? "its" : "their"} problems show as Unclassified.`
      : null,
  ].filter((note): note is string => note !== null);

  const solvedTotal = stats.solved ?? 0;

  const loaded = Object.values(snapshots).filter(
    (snapshot): snapshot is NonNullable<typeof snapshot> => snapshot !== null,
  );
  const activity = mergeActivity(loaded);
  // Each solved problem on the day of its first accepted submission, across all platforms.
  const firstAccepted = firstAcceptedView(loaded);

  // Platforms whose own language/topic stats are empty contribute counts rebuilt from their
  // recent submissions (cached per snapshot, see fallback-analytics-cache.ts); platforms that
  // supplied stats are used as they are.
  const analyticsSnapshots = loaded.map((snapshot) =>
    withFallbackAnalytics(snapshot, fallbackAnalyticsFor(snapshot)),
  );
  // Two independent background loops off the main render pass: values render immediately
  // and auto-update as each loop resolves groups.
  const { normalize: normalizeTopic } = useBackgroundTopicGrouping(analyticsSnapshots);
  const { normalize: normalizeLanguage } = useBackgroundLanguageGrouping(analyticsSnapshots);

  const topics = mergeTopics(analyticsSnapshots, normalizeTopic);
  const topicPlatforms = analyticsSnapshots
    .filter((snapshot) => Object.keys(snapshot.statistics.topic_stats ?? {}).length > 0)
    .map((snapshot) => snapshot.platform);
  const languageRows = languageShares(mergeLanguages(analyticsSnapshots, normalizeLanguage));
  const recent = recentActivity(loaded, 8, normalizeLanguage);
  const hasAnalytics = stats.difficulty !== null || topics.length > 0 || languageRows.length > 0;

  return (
    <article className="platform-panel platform-panel--unified" aria-busy={refreshing}>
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

      {/* Each .u-section holds one block of the unified tab; CSS hides a section that
          rendered nothing so it leaves no gap. Headings carry no section numbers. */}
      <div className="u-section">
        <h2 className="u-heading">Overview</h2>
        <StatsGrid stats={stats} combined />
        <p className="mute overview__note">
          Counts are added across platforms, so a problem solved on two sites counts twice.
          Streaks and Grind Days use the union of all your active days, so each day counts once.
        </p>
      </div>

      <div className="u-band">
        <div className="u-section">
          <ContestRoster
            rows={lines.map((line) => ({ platform: line.platform, contest: line.contest }))}
            totalContests={unified.contests}
          />
        </div>

        <div className="u-section">
          {activity ? (
            <SubmissionBubbleCalendar
              snapshot={activity}
              title="Coding Activity"
              firstAccepted={firstAccepted}
            />
          ) : null}
        </div>
      </div>

      <div className="u-band u-band--analytics">
        {hasAnalytics ? (
          <div className="u-section u-group">
            <h2 className="u-heading">Analytics</h2>
            <div className="analytics-grid">
              <DifficultyBreakdown
                mix={stats.difficulty}
                note={difficultyNotes.length > 0 ? difficultyNotes.join(" ") : null}
              />
              <TopicsCard
                topics={topics}
                source={
                  topicPlatforms.length < loaded.length
                    ? `Topics come from ${topicPlatforms.join(", ")} only.`
                    : null
                }
              />
              <LanguagesCard languages={languageRows} />
            </div>
          </div>
        ) : null}

      {lines.length > 0 || missing.length > 0 ? (
        <section className="squad u-section" aria-labelledby="squad-title">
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
                  <p className="squad-card__value">{Math.round(share)}%</p>
                  <p className="squad-card__count">{formatNumber(solved)} solved</p>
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
      </div>

      <div className="u-section">
        <RecentActivity items={recent} platformIcons={platformIcons} onViewAll={onOpenSubmissions} />
      </div>
    </article>
  );
}
