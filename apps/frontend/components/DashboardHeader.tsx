import type { StoredSnapshot } from "@/lib/types";

interface DashboardHeaderProps {
  snapshot: StoredSnapshot;
  fileUrl: string | null;
}

/**
 * Shows the platform username with a link to the user's profile page, and
 * a secondary link to the raw Gist snapshot file for that platform.
 *
 * Both links are optional: profile_url may be null for platforms that don't
 * expose a public profile URL, and fileUrl is null until the first successful
 * Gist write.
 */
export default function DashboardHeader({ snapshot, fileUrl }: DashboardHeaderProps) {
  const { username, profile_url, platform } = snapshot;

  return (
    <header className="dashboard-header">
      <div className="dashboard-header__identity">
        <span className="dashboard-header__platform">{platform}</span>

        {profile_url ? (
          <a
            href={profile_url}
            target="_blank"
            rel="noopener noreferrer"
            className="dashboard-header__username"
          >
            {username}
            <span className="dashboard-header__external-icon" aria-hidden="true">
              ↗
            </span>
          </a>
        ) : (
          <span className="dashboard-header__username">{username}</span>
        )}
      </div>

      {fileUrl && (
        <a
          href={fileUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="sk-link dashboard-header__gist-link"
          title="View raw snapshot in Gist"
        >
          Raw snapshot ↗
        </a>
      )}
    </header>
  );
}
