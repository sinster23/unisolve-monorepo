"""Models mirroring what the Naukri Code360 endpoints return (not the common models).

Deliberately tolerant (everything optional except the identity fields, extras ignored):
these are undocumented endpoints of the website.
"""

from pydantic import BaseModel, ConfigDict, field_validator


class _Code360(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    @field_validator("problem_submissions", "practice_topics", mode="before", check_fields=False)
    @classmethod
    def _null_list_is_empty(cls, v: object) -> object:
        """The API sends null for some list fields; treat it as empty."""
        return v if v is not None else []


class SolvedEntry(_Code360):
    """One row of `view_solved_problems`: a distinct solved problem, first solve only."""

    offering_id: int
    problem_name: str | None = None
    solved_at: str | None = None  # ISO 8601, UTC
    link: str | None = None  # None for affiliate-sourced rows; the URL is still reconstructable
    submission_type: str | None = None


class SolvedPage(_Code360):
    problem_submissions: list[SolvedEntry] = []
    total_entries: int | None = None
    total_pages: int | None = None
    current_page: int | None = None


class ProblemInfo(_Code360):
    id: int
    name: str | None = None
    difficulty: str | None = None  # EASY / MEDIUM / HARD
    practice_topics: list[str] = []
    offering_id: int | None = None


class Offering(_Code360):
    id: int | None = None
    name: str | None = None
    slug: str | None = None


class ProblemOfferable(_Code360):
    type: str | None = None
    problem: ProblemInfo | None = None


class ProblemDetail(_Code360):
    offerable: ProblemOfferable | None = None
    offering: Offering | None = None


class CodeSubmission(_Code360):
    language: str | None = None
    language_token: str | None = None


class SubmissionBody(_Code360):
    type: str | None = None
    code_submission: CodeSubmission | None = None


class RawSubmission(_Code360):
    """One attempt from `submission/list`."""

    id: int
    offering_id: int | None = None
    problem_id: int | None = None
    created_date: int | None = None  # unix seconds, UTC
    percentage_score: float | None = None
    percentage_score_without_penalty: float | None = None
    is_best: bool = False
    submission: SubmissionBody | None = None

    @field_validator("is_best", mode="before")
    @classmethod
    def _null_is_false(cls, v: object) -> object:
        return v if v is not None else False


class Identity(_Code360):
    id: int | None = None
    name: str | None = None
    screen_name: str | None = None
    uuid: str | None = None