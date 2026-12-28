/**
 * TypeScript representations of the Pydantic models returned by the FastAPI
 * backend.
 *
 * Backend sources:
 * - apps/backend/app/models/common.py
 * - apps/backend/app/storage/models.py
 * - apps/backend/app/api/schemas.py
 */

export type ISODateTime = string;
export type ISODate = string;

export type Difficulty = "easy" | "medium" | "hard" | "unknown";

export type AuthStatus =
  | "not_required"
  | "not_configured"
  | "authenticated"
  | "failed";

export type CollectionStatus = "complete" | "partial" | "unavailable";

export type RefreshStatus = "fresh" | "refreshed" | "rejected";

export type EntryStatus = "success" | "partial" | "rejected" | "failed";

export interface SolvedProblem {
  problem_id: string | null;
  title: string;
  problem_url: string | null;
  difficulty: Difficulty;

  /**
   * Last known successful submission time.
   * This is not necessarily when the problem was first solved.
   */
  last_submitted_at: ISODateTime | null;

  /**
   * First known successful submission time.
   * This is not necessarily the most recent successful submission.
   */
  first_submitted_at: ISODateTime | null;

  topics: string[];
}

export interface Submission {
  submission_id: string;
  problem_id: string | null;
  problem_title: string;
  problem_url: string | null;
  submitted_at: ISODateTime | null;
  status: string;
  language: string | null;
}

export interface ContestStatistics {
  rating: number | null;
  max_rating: number | null;
  rank_title: string | null;
  contests_attended: number | null;
}

export interface PlatformStatistics {
  total_solved: number | null;
  easy_solved: number | null;
  medium_solved: number | null;
  hard_solved: number | null;
  total_submissions: number | null;
  accepted_submissions: number | null;
  language_stats: Record<string, number>;
  topic_stats: Record<string, number>;
  contest: ContestStatistics | null;
}

export interface ActivityCalendar {
  active_years: number[];
  current_streak: number | null;
  total_active_days: number | null;

  /**
   * Keys are ISO dates in YYYY-MM-DD format.
   */
  daily_counts: Record<ISODate, number>;
}

export interface FetchMetadata {
  auth_status: AuthStatus;
  solved_problems_status: CollectionStatus;
  solved_problems_expected: number | null;
  failed_sections: string[];
  warnings: string[];

  /**
   * Computed by the backend. True when the solved-problem collection is
   * complete and no sections failed.
   */
  is_complete: boolean;
}

export interface PlatformData {
  platform: string;
  username: string;
  profile_url: string | null;
  fetched_at: ISODateTime;
  statistics: PlatformStatistics;
  solved_problems: SolvedProblem[];
  recent_submissions: Submission[];
  activity: ActivityCalendar | null;
  metadata: FetchMetadata;
}

export interface StoredSnapshot extends PlatformData {
  /**
   * Time at which this snapshot was accepted and persisted.
   */
  updated_at: ISODateTime;
}

export interface PlatformEntry {
  status: EntryStatus;
  is_complete: boolean;
  last_attempted_at: ISODateTime | null;
  last_successful_at: ISODateTime | null;
  failed_sections: string[];
  stored_records: number;
  last_error: string | null;
}

export interface Manifest {
  schema_version: number;
  last_sync_attempt: ISODateTime | null;
  platforms: Record<string, PlatformEntry>;
}

export interface ProfileResponse {
  /**
   * Null until the first successful refresh creates the Gist.
   */
  gist_id: string | null;
  gist_url: string | null;

  /**
   * Configured platform keys mapped to their icon SVG URLs.
   */
  configured_platforms: Record<string, string>;

  /**
   * Public details about the profile owner (from the backend's profile.json). Null or
   * missing when none are configured, and missing in profiles cached by older versions.
   */
  owner?: OwnerProfile | null;
}

export interface OwnerLinks {
  github: string | null;
  linkedin: string | null;
  youtube: string | null;
  portfolio: string | null;
}

/** Mirrors apps/backend/app/models/owner.py. Also stored as profile.json in the Gist. */
export interface OwnerProfile {
  name: string | null;
  username: string | null;
  headline: string | null;
  bio: string | null;
  avatar_url: string | null;
  /** Optional wide image behind the profile header. Null means the default dark header. */
  banner_url: string | null;
  location: string | null;
  organization: string | null;
  joined_year: number | null;
  links: OwnerLinks;
}

export interface RefreshResponse {
  platform: string;
  status: RefreshStatus;

  /**
   * True only when the stored snapshot was replaced.
   */
  updated: boolean;

  reason: string;
  snapshot: StoredSnapshot | null;

  /**
   * Public URL for the platform JSON file stored in the Gist.
   */
  file_url: string | null;
}