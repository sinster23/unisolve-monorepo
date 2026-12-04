"use client";

import type { PlatformState } from "@/lib/use-dashboard-data";
import DashboardHeader from "./DashboardHeader";
import { DifficultyBreakdown } from "./DifficultyBreakdown";
import EmptyState from "./EmptyState";
import ErrorState from "./ErrorState";
import RefreshBar from "./RefreshBar";
import { StatsGrid } from "./StatsGrid";

interface PlatformPanelProps {
  platform: string | null;

  /** This platform's preloaded data. The panel never fetches anything itself. */
  state: PlatformState | undefined;

  /** Ask the backend to check this platform again. */
  onRefresh: () => void;
}

/**
 * Shows one platform from data that was loaded (or restored from the client cache) before
 * the dashboard opened. It only decides what the user sees for failure, empty, partial and
 * successful data, so switching tabs is instant and makes no request.
 */
export default function PlatformPanel({ platform, state, onRefresh }: PlatformPanelProps) {
  if (!platform) {
    return (
      <EmptyState
        title="No platform selected"
        message="Configure a platform in the backend to display its profile."
      />
    );
  }

  const snapshot = state?.snapshot ?? null;
  const error = state?.error ?? null;
  const refreshing = state?.refreshing ?? false;

  if (error && !snapshot) {
    return <ErrorState error={error} onRetry={onRefresh} retrying={refreshing} />;
  }

  if (!snapshot) {
    return (
      <div className="platform-empty">
        <EmptyState />
        <sakuga-button
          className="platform-empty__button"
          onClick={onRefresh}
          disabled={refreshing || undefined}
        >
          {refreshing ? "Collecting…" : "Collect snapshot"}
        </sakuga-button>
      </div>
    );
  }

  const metadata = snapshot.metadata;
  const notices = [
    ...metadata.failed_sections.map((section) => `Could not load: ${section}`),
    ...metadata.warnings,
  ];

  return (
    <article className="platform-panel" aria-busy={refreshing}>
      <DashboardHeader snapshot={snapshot} fileUrl={state?.fileUrl ?? null} />

      <RefreshBar
        updatedAt={snapshot.updated_at}
        status={state?.status ?? null}
        reason={state?.reason ?? null}
        refreshing={refreshing}
        onRefresh={onRefresh}
      />

      {error ? (
        <div className="platform-panel__inline-error" role="alert">
          The update check failed: {error.message}. The existing snapshot is still shown.
        </div>
      ) : null}

      {!metadata.is_complete || notices.length > 0 ? (
        <section className="data-notice" aria-labelledby="data-notice-title">
          <h2 id="data-notice-title">
            {metadata.is_complete ? "Collection notes" : "Partial data"}
          </h2>
          <p>
            {metadata.is_complete
              ? "The snapshot was collected with the following notes."
              : "Some sections could not be collected. Available data is shown below."}
          </p>
          {notices.length > 0 ? (
            <ul>
              {notices.map((notice, index) => (
                <li key={`${notice}-${index}`}>{notice}</li>
              ))}
            </ul>
          ) : null}
        </section>
      ) : null}

      <StatsGrid statistics={snapshot.statistics} activity={snapshot.activity} />
      <DifficultyBreakdown statistics={snapshot.statistics} />
    </article>
  );
}
