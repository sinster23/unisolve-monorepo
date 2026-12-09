import type { StoredSnapshot } from "./types";

const GIST_API_BASE = "https://api.github.com/gists";
const GIST_HOST = "gist.github.com";
const GIST_ID_RE = /^[a-zA-Z0-9_-]+$/;
const PLATFORM_KEY_RE = /^[a-z0-9_-]{1,32}$/;
const GIST_TIMEOUT_MS = 15_000;

export type GistSyncErrorKind =
  | "not_found"
  | "rate_limited"
  | "forbidden"
  | "server"
  | "network"
  | "malformed";

export class GistSyncError extends Error {
  readonly kind: GistSyncErrorKind;
  readonly status: number | null;

  constructor(kind: GistSyncErrorKind, message: string, status: number | null = null) {
    super(message);
    this.name = "GistSyncError";
    this.kind = kind;
    this.status = status;
  }
}

interface GitHubGistFile {
  content?: unknown;
  truncated?: unknown;
  raw_url?: unknown;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Extracts the Gist ID from `https://gist.github.com/<id>` or `/<user>/<id>`. */
export function parseGistId(gistUrl: string): string | null {
  let parsed: URL;
  try {
    parsed = new URL(gistUrl.trim());
  } catch {
    return null;
  }

  if (parsed.protocol !== "https:" || parsed.hostname !== GIST_HOST) return null;

  const segments = parsed.pathname.split("/").filter(Boolean);
  if (segments.length !== 1 && segments.length !== 2) return null;

  const id = segments[segments.length - 1];
  return id && GIST_ID_RE.test(id) ? id : null;
}

/** Structural guard matching the snapshot fields required by the dashboard. */
export function isStoredSnapshot(value: unknown): value is StoredSnapshot {
  if (!isRecord(value)) return false;

  return (
    typeof value.platform === "string" &&
    value.platform.length > 0 &&
    typeof value.updated_at === "string" &&
    !Number.isNaN(Date.parse(value.updated_at)) &&
    isRecord(value.statistics) &&
    Array.isArray(value.solved_problems) &&
    Array.isArray(value.recent_submissions) &&
    isRecord(value.metadata) &&
    Array.isArray(value.metadata.failed_sections) &&
    Array.isArray(value.metadata.warnings)
  );
}

function platformFromFilename(filename: string): string | null {
  if (!filename.endsWith(".json")) return null;
  const platform = filename.slice(0, -".json".length);
  if (platform === "manifest" || !PLATFORM_KEY_RE.test(platform)) return null;
  return platform;
}

async function fetchWithTimeout(url: string, init?: RequestInit): Promise<Response> {
  try {
    return await fetch(url, {
      ...init,
      signal: AbortSignal.timeout(GIST_TIMEOUT_MS),
    });
  } catch (error) {
    throw new GistSyncError(
      "network",
      error instanceof Error ? error.message : "Network request to GitHub failed.",
    );
  }
}

async function readResponseText(response: Response): Promise<string> {
  try {
    return await response.text();
  } catch (error) {
    throw new GistSyncError(
      "network",
      error instanceof Error ? error.message : "Failed reading GitHub response.",
    );
  }
}

async function classifyHttpError(response: Response, allowNotFound: boolean): Promise<GistSyncError> {
  const { status } = response;

  if (status === 404) {
    return new GistSyncError(
      allowNotFound ? "not_found" : "malformed",
      allowNotFound ? "Snapshot Gist was not found." : "Gist raw file was not found.",
      status,
    );
  }
  if (status === 429) {
    return new GistSyncError("rate_limited", "GitHub API rate limit exceeded.", status);
  }
  if (status === 403) {
    const remaining = response.headers.get("x-ratelimit-remaining");
    const retryAfter = response.headers.get("retry-after");
    let bodyText = "";
    try {
      bodyText = await response.text();
    } catch {
      // Ignore unreadable error bodies; status/headers still classify 403.
    }
    const isRateLimited =
      remaining === "0" || retryAfter !== null || /rate limit/i.test(bodyText);
    return new GistSyncError(
      isRateLimited ? "rate_limited" : "forbidden",
      isRateLimited ? "GitHub API rate limit exceeded." : "Access to GitHub Gist was forbidden.",
      status,
    );
  }
  if (status === 401) {
    return new GistSyncError("forbidden", "Access to GitHub Gist was unauthorized.", status);
  }
  if (status >= 500) {
    return new GistSyncError("server", `GitHub returned HTTP ${status}.`, status);
  }
  return new GistSyncError("malformed", `GitHub returned HTTP ${status}.`, status);
}

async function readGistFileText(file: GitHubGistFile): Promise<string | null> {
  if (file.truncated === true || typeof file.content !== "string") {
    if (typeof file.raw_url !== "string" || file.raw_url.trim() === "") return null;

    let rawParsed: URL;
    try {
      rawParsed = new URL(file.raw_url);
    } catch {
      return null;
    }
    if (rawParsed.protocol !== "https:") return null;

    const rawResponse = await fetchWithTimeout(file.raw_url);
    if (!rawResponse.ok) {
      throw await classifyHttpError(rawResponse, false);
    }
    return readResponseText(rawResponse);
  }

  return file.content;
}

/**
 * Fetches all valid `<platform>.json` snapshots from a public GitHub Gist.
 *
 * Ignores `manifest.json`, non-platform filenames, and individual corrupted or
 * unreadable snapshot files; throws `GistSyncError` when the Gist itself cannot
 * be fetched or parsed.
 */
export async function fetchGistSnapshots(gistUrl: string): Promise<Record<string, StoredSnapshot>> {
  const gistId = parseGistId(gistUrl);
  if (!gistId) {
    throw new GistSyncError("malformed", "Invalid Gist URL.");
  }

  const response = await fetchWithTimeout(`${GIST_API_BASE}/${encodeURIComponent(gistId)}`, {
    headers: { Accept: "application/vnd.github+json" },
  });
  if (!response.ok) {
    throw await classifyHttpError(response, true);
  }

  const bodyText = await readResponseText(response);
  let payload: unknown;
  try {
    payload = JSON.parse(bodyText);
  } catch {
    throw new GistSyncError("malformed", "GitHub Gist response was not valid JSON.");
  }

  if (!isRecord(payload) || !isRecord(payload.files)) {
    throw new GistSyncError("malformed", "Unexpected GitHub Gist response shape.");
  }

  const entries: Array<[string, GitHubGistFile]> = [];
  for (const [filename, fileValue] of Object.entries(payload.files)) {
    const platform = platformFromFilename(filename);
    if (!platform || !isRecord(fileValue)) continue;
    entries.push([platform, fileValue as GitHubGistFile]);
  }

  const snapshots: Record<string, StoredSnapshot> = {};
  await Promise.all(
    entries.map(async ([platform, file]) => {
      try {
        const text = await readGistFileText(file);
        if (text === null) return;

        let parsed: unknown;
        try {
          parsed = JSON.parse(text);
        } catch {
          return; // Skip unreadable platform JSON, matching backend GistStore.load_all.
        }

        if (isStoredSnapshot(parsed)) {
          snapshots[platform] = parsed;
        }
      } catch (error) {
        console.warn(`[gist-sync] Skipping ${platform} snapshot:`, error);
      }
    }),
  );

  return snapshots;
}
