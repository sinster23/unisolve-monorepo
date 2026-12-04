import type { ApiError, ApiErrorKind } from "@/lib/api";

interface ErrorStateProps {
  error: ApiError;
  onRetry: () => void;
  retrying?: boolean;
}

const ERROR_CONTENT: Record<ApiErrorKind, { title: string; fallback: string }> = {
  unreachable: {
    title: "Backend unavailable",
    fallback: "Check that the API is running and the frontend API URL is correct.",
  },
  unsupported: {
    title: "Platform not supported",
    fallback: "There is no scraper registered for this platform.",
  },
  not_configured: {
    title: "Platform not configured",
    fallback: "Add a username or credentials for this platform in the backend configuration.",
  },
  upstream: {
    title: "Could not collect data",
    fallback: "The platform scraper or Gist storage failed. Your existing snapshot was not replaced.",
  },
  server: {
    title: "Backend error",
    fallback: "The backend could not complete this request.",
  },
  client: {
    title: "Request rejected",
    fallback: "The backend rejected this request.",
  },
  unknown: {
    title: "Something went wrong",
    fallback: "An unexpected error prevented this platform from loading.",
  },
};

/**
 * Translates typed API errors into useful, user-facing recovery messages.
 * The backend's detail is retained when available, while each error kind has
 * a clear fallback. Unsupported and unconfigured platforms are not retryable
 * until configuration changes, so their retry button is intentionally hidden.
 */
export default function ErrorState({ error, onRetry, retrying = false }: ErrorStateProps) {
  const content = ERROR_CONTENT[error.kind];
  const canRetry = error.kind !== "unsupported" && error.kind !== "not_configured";
  const message = error.message.trim() || content.fallback;

  return (
    <section className="error-state" role="alert">
      <div className="error-state__icon" aria-hidden="true">
        !
      </div>
      <h2 className="error-state__title">{content.title}</h2>
      <p className="error-state__message">{message}</p>

      {canRetry && (
        <sakuga-button
          className="error-state__retry"
          onClick={onRetry}
          disabled={retrying || undefined}
        >
          {retrying ? "Retrying…" : "Try again"}
        </sakuga-button>
      )}
    </section>
  );
}
