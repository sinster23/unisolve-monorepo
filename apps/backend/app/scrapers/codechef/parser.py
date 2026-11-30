"""Turns CodeChef pages into CodeChef-specific models. Pure functions, no I/O.

The profile page is server-rendered HTML; the rating history and the heatmap are
JSON assigned to JavaScript variables inside <script> tags. The submissions
endpoint returns JSON whose `content` field is an HTML table.
"""

import json
import re
from datetime import datetime
from typing import Any

from bs4 import BeautifulSoup
from pydantic import TypeAdapter, ValidationError

from app.scrapers.codechef.exceptions import ResponseParsingError
from app.scrapers.codechef.models import (
    CCHeatmapDay,
    CCProfile,
    CCRatingEntry,
    CCSubmission,
    CCSubmissionsPage,
)
from app.scrapers.codechef.queries import SITE_TIMEZONE

_RATING_HISTORY = TypeAdapter(list[CCRatingEntry])
_HEATMAP = TypeAdapter(list[CCHeatmapDay])

# "08:38 PM 25/03/26" (DD/MM/YY). Parsed by hand: strptime's %p depends on the locale.
_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*([AP]M)\s+(\d{1,2})/(\d{1,2})/(\d{2})\s*$", re.I)
_SCORE_RE = re.compile(r"\((\d+)\)")
_SOLUTION_RE = re.compile(r"/viewsolution/(\d+)")
_PROBLEM_HREF_RE = re.compile(r"^/(?:([^/]+)/)?problems/([^/?#]+)")


# ---- helpers -------------------------------------------------------------------
def parse_site_time(text: str | None) -> datetime | None:
    """CodeChef's displayed time -> timezone-aware (IST) datetime; None if unparseable."""
    match = _TIME_RE.match(text or "")
    if not match:
        return None
    hour, minute, meridiem, day, month, year = match.groups()
    hour_24 = int(hour) % 12 + (12 if meridiem.upper() == "PM" else 0)
    try:
        return datetime(2000 + int(year), int(month), int(day), hour_24, int(minute), tzinfo=SITE_TIMEZONE)
    except ValueError:
        return None


def _first_int(pattern: str, text: str) -> int | None:
    match = re.search(pattern, text)
    return int(match.group(1)) if match else None


def _embedded_json(soup: BeautifulSoup, name: str) -> Any | None:
    """JSON assigned to `var <name> = ...` in a <script>. None if the variable is absent."""
    pattern = re.compile(rf"(?:var|let|const)\s+{re.escape(name)}\s*=\s*(?=[\[{{])")
    for script in soup.find_all("script"):
        text = script.string or script.get_text() or ""
        match = pattern.search(text)
        if not match:
            continue
        try:
            value, _ = json.JSONDecoder().raw_decode(text[match.end():])
        except ValueError as exc:
            raise ResponseParsingError(f"CodeChef script variable '{name}' is not valid JSON.") from exc
        return value
    return None


# ---- profile page --------------------------------------------------------------
def parse_profile(html: str, requested_handle: str) -> CCProfile:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(strip=True) if soup.title else ""
    if "user profile" not in title.lower():
        raise ResponseParsingError("CodeChef page is not a user profile (layout may have changed).")

    text = soup.get_text("\n", strip=True)
    handle = title.split("|")[0].strip()
    if handle.lower() != requested_handle.lower():
        handle = requested_handle

    rating_node = soup.select_one(".rating-number")
    rating_text = rating_node.get_text(strip=True) if rating_node else ""
    star_node = soup.select_one(".rating-star")
    stars = star_node.get_text().count("★") if star_node else 0
    header = soup.select_one(".rating-header")
    header_text = header.get_text(" ", strip=True) if header else ""

    try:
        history = _RATING_HISTORY.validate_python(_embedded_json(soup, "all_rating") or [])
        heatmap = _HEATMAP.validate_python(_embedded_json(soup, "userDailySubmissionsStats") or [])
    except (ValidationError, ValueError) as exc:
        raise ResponseParsingError("Unexpected shape of CodeChef rating/heatmap data.") from exc

    return CCProfile(
        handle=handle,
        rating=int(rating_text) if rating_text.isdigit() else None,
        stars=stars or None,
        division=_first_int(r"\(Div\s*(\d)\)", header_text),
        highest_rating=_first_int(r"Highest Rating\s*(\d+)", text),
        global_rank=_first_int(r"(\d+)\s*Global Rank", text),
        country_rank=_first_int(r"(\d+)\s*Country Rank", text),
        contests_participated=_first_int(r"No\. of Contests Participated:\s*(\d+)", text),
        total_problems_solved=_first_int(r"Total Problems Solved:\s*(\d+)", text),
        rating_history=history,
        heatmap=heatmap,
    )


# ---- /recent/user ----------------------------------------------------------------
def parse_submission_rows(content_html: str) -> list[CCSubmission]:
    soup = BeautifulSoup(content_html or "", "html.parser")
    rows: list[CCSubmission] = []
    for tr in soup.select("table.dataTable tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 5:  # header row or filler
            continue
        time_text = (cells[0].get("title") or "").strip() or None
        link = cells[1].find("a")
        href_match = _PROBLEM_HREF_RE.match(link.get("href", "")) if link else None
        code = (cells[1].get("title") or cells[1].get_text(strip=True)).strip()
        if not code:
            continue
        status_icon = cells[2].find("span", attrs={"title": True})
        score_match = _SCORE_RE.search(cells[2].get("title") or "")
        solution_link = cells[4].find("a", href=True)
        solution_match = _SOLUTION_RE.search(solution_link["href"]) if solution_link else None
        rows.append(
            CCSubmission(
                time_text=time_text,
                submitted_at=parse_site_time(time_text),
                problem_code=code,
                contest_code=href_match.group(1) if href_match else None,
                result=(status_icon.get("title") if status_icon else "") or "",
                score=int(score_match.group(1)) if score_match else None,
                language=(cells[3].get("title") or cells[3].get_text(strip=True)).strip() or None,
                solution_id=solution_match.group(1) if solution_match else None,
            )
        )
    return rows


def parse_submissions_payload(payload: Any) -> CCSubmissionsPage:
    if not isinstance(payload, dict) or "content" not in payload:
        raise ResponseParsingError("CodeChef submissions response had no 'content' field.")
    max_page = payload.get("max_page")
    try:
        max_page = int(max_page) if max_page is not None else None
    except (TypeError, ValueError) as exc:
        raise ResponseParsingError("CodeChef submissions 'max_page' is not a number.") from exc
    return CCSubmissionsPage(max_page=max_page, submissions=parse_submission_rows(str(payload["content"])))