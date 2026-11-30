"""Models mirroring what CodeChef returns (not the common models).

The parser fills these from the profile page and the recent-submissions endpoint.
"""

from datetime import date
from typing import Annotated, Any

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, field_validator


def _to_int(value: Any) -> int:
    return int(str(value).strip())


def _to_int_or_none(value: Any) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    return int(str(value).strip())


class _CC(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")


# ---- profile page: `all_rating` script variable --------------------------------
class CCRatingEntry(_CC):
    """One rated contest. CodeChef sends every number as a string."""

    code: str
    name: str | None = None
    rating: Annotated[int, BeforeValidator(_to_int)]  # rating AFTER this contest
    rank: Annotated[int | None, BeforeValidator(_to_int_or_none)] = None
    end_date: str | None = None


# ---- profile page: `userDailySubmissionsStats` script variable ------------------
class CCHeatmapDay(_CC):
    """Submissions on one day (IST). Dates are not zero-padded: "2026-9-30"."""

    day: date = Field(alias="date")
    value: int = 0

    @field_validator("day", mode="before")
    @classmethod
    def _parse_day(cls, value: Any) -> Any:
        if isinstance(value, str):
            year, month, day = (int(part) for part in value.strip().split("-"))
            return date(year, month, day)
        return value


class CCProfile(_CC):
    """Everything read from the profile page. None means "not on the page"."""

    handle: str
    rating: int | None = None  # current rating shown in the header
    stars: int | None = None
    division: int | None = None
    highest_rating: int | None = None
    global_rank: int | None = None
    country_rank: int | None = None
    contests_participated: int | None = None
    total_problems_solved: int | None = None
    rating_history: list[CCRatingEntry] = Field(default_factory=list)
    heatmap: list[CCHeatmapDay] = Field(default_factory=list)


# ---- /recent/user ----------------------------------------------------------------
class CCSubmission(_CC):
    time_text: str | None = None  # as shown, minute resolution, IST
    submitted_at: AwareDatetime | None = None
    problem_code: str
    contest_code: str | None = None  # None => practice (/problems/CODE)
    result: str  # the status icon's title: "accepted", "wrong answer", ...
    score: int | None = None  # "(100)" -> 100; blank for failed attempts
    language: str | None = None
    solution_id: str | None = None  # absent for most practice submissions

    @property
    def key(self) -> tuple:
        return (self.time_text, self.problem_code, self.result, self.language, self.solution_id)


class CCSubmissionsPage(_CC):
    max_page: int | None = None
    submissions: list[CCSubmission] = Field(default_factory=list)