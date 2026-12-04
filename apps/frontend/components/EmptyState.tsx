interface EmptyStateProps {
  title?: string;
  message?: string;
}

/**
 * A neutral state for valid situations where there is no dashboard data to
 * display, such as an account that has not produced its first snapshot yet.
 */
export default function EmptyState({
  title = "No snapshot yet",
  message = "Refresh this platform to collect its first profile snapshot.",
}: EmptyStateProps) {
  return (
    <section className="empty-state" role="status">
      <div className="empty-state__icon" aria-hidden="true">
        —
      </div>
      <h2 className="empty-state__title">{title}</h2>
      <p className="empty-state__message">{message}</p>
    </section>
  );
}
