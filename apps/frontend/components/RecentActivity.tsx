import { formatAbsoluteTime, formatRelativeTime } from "@/lib/format";
import { iconUrlFor } from "@/lib/svg-cache";
import type { RecentItem } from "@/lib/unified-analytics";
import { PlatformBadge } from "./PlatformBadge";

/** Only plain web links become links; anything else is shown as text. */
export function isHttpUrl(url: string | null): url is string {
  return url !== null && /^https?:\/\//i.test(url);
}

export interface RecentActivityProps {
  items: RecentItem[];
  platformIcons?: Record<string, string>;

  /** When given, a button opens the full Submissions page. */
  onViewAll?: () => void;
}

/** The newest submissions across all platforms. Renders nothing when there are none. */
export function RecentActivity({ items, platformIcons, onViewAll }: RecentActivityProps) {
  if (items.length === 0) return null;

  return (
    <section className="recent" aria-labelledby="recent-title">
      <div className="recent__header">
        <h2 id="recent-title">Recent Activity</h2>
        <span>latest submissions, all platforms</span>
        {onViewAll ? (
          <sakuga-button className="compact-button" onClick={onViewAll}>
            View all submissions →
          </sakuga-button>
        ) : null}
      </div>

      <ul className="recent__list">
        {items.map((item) => (
          <li key={`${item.platform}-${item.at}-${item.title}`} className="recent-row">
            <PlatformBadge
              platform={item.platform}
              iconUrl={iconUrlFor(item.platform, platformIcons)}
            />

            <div className="recent-row__body">
              <p className="recent-row__title">
                {isHttpUrl(item.url) ? (
                  <a href={item.url} target="_blank" rel="noopener noreferrer">
                    {item.title}
                  </a>
                ) : (
                  item.title
                )}
              </p>
              <p className="recent-row__meta" title={formatAbsoluteTime(item.at)}>
                <span className="recent-row__platform">{item.platform}</span>
                {item.language ? ` · ${item.language}` : ""}
                {` · ${formatRelativeTime(item.at)}`}
              </p>
            </div>

            <span
              className={`recent-row__status ${
                item.accepted ? "recent-row__status--ok" : "recent-row__status--fail"
              }`}
            >
              {item.accepted ? "Accepted" : item.status}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
