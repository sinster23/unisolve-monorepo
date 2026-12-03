"""Models mirroring what the NeetCode endpoints return (not the common models).

They are deliberately tolerant (everything optional, extras ignored) because NeetCode's
APIs are undocumented and change shape without notice. Timestamps stay raw strings:
parsing them is the normalizer's job.
"""

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _NC(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")


# ---- identity --------------------------------------------------------------------
class UserInfo(_NC):
    """`getUserInfo`. The email and uid identify the account but must never be logged."""

    uid: str | None = None
    anon_username: str | None = Field(None, alias="anonUsername")
    display_name: str | None = Field(None, alias="displayName")
    email: str | None = None
    photo_url: str | None = Field(None, alias="photoURL")
    country: str | None = None
    joined: str | None = None


# ---- streak / activity -----------------------------------------------------------
class ActivityDayCount(_NC):
    """One entry of `getUserStreakData.activityByDate`."""

    has_activity: bool | None = Field(None, alias="hasActivity")
    count: int = 0


class StreakData(_NC):
    """`getUserStreakData`. `activity_by_date` is the COMPLETE history: the UI's
    20-days-per-page dropdown is client-side only."""

    current_streak: int | None = Field(None, alias="currentStreak")
    max_streak: int | None = Field(None, alias="maxStreak")
    joined: str | None = None
    activity_by_date: dict[str, ActivityDayCount] = Field(
        default_factory=dict, alias="activityByDate"
    )


# ---- statistics ------------------------------------------------------------------
class ProblemSetStats(_NC):
    completed: int = 0
    total: int = 0


class UserStats(_NC):
    """`getUserStats`: per-practice-set progress. `problems.NeetCode150.completed`
    counts only the 1104-problem NeetCode150 set."""

    problems: dict[str, ProblemSetStats] = Field(default_factory=dict)


class DifficultyBucket(_NC):
    completed: int = 0
    total: int = 0


class ProfileByHandle(_NC):
    """`getProfileByHandle` (public). `nc_all_difficulty_stats` covers the full
    1134-problem practice set (NeetCode150 + core skills): the authoritative
    easy/medium/hard solved totals."""

    anon_username: str | None = Field(None, alias="anonUsername")
    current_streak: int | None = Field(None, alias="currentStreak")
    max_streak: int | None = Field(None, alias="maxStreak")
    joined_year: int | None = Field(None, alias="joinedYear")
    total_solved_or_submissions: int | None = Field(None, alias="totalSolvedOrSubmissions")
    nc_all_difficulty_stats: dict[str, DifficultyBucket] = Field(
        default_factory=dict, alias="ncAllDifficultyStats"
    )


# ---- per-day submissions ---------------------------------------------------------
class RawSubmission(_NC):
    """One entry of `getUserDailyActivity.submissions`. The only source of timestamps."""

    problem_id: str | None = Field(None, alias="problemId")
    problem_name: str | None = Field(None, alias="problemName")
    difficulty: str | None = None  # "Easy" / "Medium" / "Hard" / ""
    language: str | None = None
    timestamp: str | None = None  # ISO 8601 UTC, e.g. 2026-12-03T18:56:43.342Z
    v2_submission_index: int | None = Field(None, alias="v2SubmissionIndex")
    status: str | None = None  # "Accepted", "Wrong Answer", ...
    time: str | int | None = None
    memory: str | int | None = None


class DailyActivity(_NC):
    """`getUserDailyActivity(date=YYYY-MM-DD)`: one Firestore document per day."""

    date: str | None = None
    total_submissions: int | None = Field(None, alias="totalSubmissions")
    accepted_count: int | None = Field(None, alias="acceptedCount")
    submissions: list[RawSubmission] = Field(default_factory=list)

    @field_validator("submissions", mode="before")
    @classmethod
    def _none_to_empty(cls, v):
        return [] if v is None else v


# ---- problem catalog ---------------------------------------------------------------
class CatalogEntry(_NC):
    """One entry of the public problem list. There is NO title field; keys are slugs."""

    difficulty: str | None = None  # "Easy" / "Medium" / "Hard" / "" (empty for 234 entries)
    free: bool | None = None
    tag: str | None = None
    topics: list[str] = Field(default_factory=list)
