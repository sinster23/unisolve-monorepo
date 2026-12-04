"use client";

import { useEffect, useRef } from "react";
import { formatAbsoluteTime, formatRelativeTime } from "@/lib/format";
import type { RefreshStatus } from "@/lib/types";
import type { SakugaButtonElement } from "@/types/sakuga";

interface RefreshBarProps {
  updatedAt: string;
  status: RefreshStatus | null;
  reason: string | null;
  refreshing: boolean;
  onRefresh: () => void;
}

const STATUS_LABEL: Record<RefreshStatus, string> = {
  fresh: "Already up to date",
  refreshed: "Updated successfully",
  rejected: "Update rejected",
};

/**
 * Reports snapshot freshness and triggers a normal backend freshness check.
 * The button does not force a scrape: the backend remains the authority on
 * whether the stored Gist snapshot is fresh enough to return.
 */
export default function RefreshBar({
  updatedAt,
  status,
  reason,
  refreshing,
  onRefresh,
}: RefreshBarProps) {
  const buttonRef = useRef<SakugaButtonElement>(null);
  const wasRefreshing = useRef(false);

  // When a check finishes without being rejected, land Sakuga's check mark on the button.
  useEffect(() => {
    if (wasRefreshing.current && !refreshing && (status === "fresh" || status === "refreshed")) {
      buttonRef.current?.done();
    }
    wasRefreshing.current = refreshing;
  }, [refreshing, status]);

  return (
    <section className="refresh-bar" aria-label="Snapshot freshness">
      <div className="refresh-bar__copy" aria-live="polite">
        <p className="refresh-bar__updated">
          Updated {formatRelativeTime(updatedAt)}
          <sakuga-tooltip
            className="refresh-bar__tip"
            text={formatAbsoluteTime(updatedAt)}
            label="Show exact update time"
          ></sakuga-tooltip>
        </p>
        {refreshing ? (
          <p className="refresh-bar__status">Checking for updates…</p>
        ) : status ? (
          <p className={`refresh-bar__status refresh-bar__status--${status}`}>
            {STATUS_LABEL[status]}
            {status === "rejected" && reason ? `: ${reason}` : ""}
          </p>
        ) : null}
      </div>

      <sakuga-button
        ref={buttonRef}
        className="refresh-bar__button"
        onClick={onRefresh}
        disabled={refreshing || undefined}
      >
        {refreshing ? "Checking…" : "Check for updates"}
      </sakuga-button>

      {refreshing ? (
        <div className="refresh-bar__progress" role="progressbar" aria-label="Checking for updates" />
      ) : null}
    </section>
  );
}
