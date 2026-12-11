"""One-shot live check for the LeetCode adapter.

Reads LEETCODE_USERNAME / LEETCODE_PASSWORD or LEETCODE_SESSION / LEETCODE_CSRF_TOKEN
from the root .env, runs fetch_all(), and writes everything needed for
verification to tests/leetcode/live_output.json:

  - the normalized PlatformData
  - the raw (pre-normalization) GraphQL `data` of every request made
  - automatic consistency checks

Run from apps/backend:   python -m tests.leetcode.live_check
Cookies and tokens are never written; the script aborts if they would be.
"""

import asyncio
import json
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import get_settings
from app.scrapers.leetcode.normalizer import _identity_key
from app.scrapers.leetcode.scraper import LeetCodeScraper

OUTPUT = Path(__file__).with_name("live_output.json")


def run_checks(data) -> list[dict]:
    stats, solved, meta = data.statistics, data.solved_problems, data.metadata
    by_diff = Counter(p.difficulty.value for p in solved)
    urls = [str(p.problem_url) for p in solved]
    stamps = [
        stamp
        for problem in solved
        for stamp in (problem.first_submitted_at, problem.last_submitted_at)
    ] + [s.submitted_at for s in data.recent_submissions]

    # first/last_submitted_at must be derived from the ACCEPTED submissions (the successful
    # solves), never from a failed re-attempt. The join key is the adapter's own.
    accepted: dict[str, list] = {}
    for sub in data.recent_submissions:
        if (sub.status or "").strip().lower() != "accepted" or sub.submitted_at is None:
            continue
        accepted.setdefault(_identity_key(sub.problem_url, sub.problem_id, sub.problem_title), []).append(
            sub.submitted_at
        )
    time_mismatches = []
    for problem in solved:
        times = accepted.get(_identity_key(problem.problem_url, problem.problem_id, problem.title) or "")
        if not times:
            continue
        if problem.first_submitted_at != min(times) or problem.last_submitted_at != max(times):
            time_mismatches.append(
                f"{problem.problem_id}: first={problem.first_submitted_at} last={problem.last_submitted_at} "
                f"accepted=[{min(times)}, {max(times)}]"
            )

    act = data.activity
    days = sorted(act.daily_counts) if act else []
    years_with_data = sorted({d.year for d in days})
    today = datetime.now(timezone.utc).date()
    expect_zero_streak = bool(days) and days[-1] < today - timedelta(days=1)

    def check(name: str, ok: bool, detail: str = "") -> dict:
        return {"check": name, "ok": bool(ok), "detail": detail}

    return [
        check("statistics present", stats.total_solved is not None, f"total_solved={stats.total_solved}"),
        check("language/topic stats present", bool(stats.language_stats) and bool(stats.topic_stats)),
        check("recent submissions present", len(data.recent_submissions) > 0, f"{len(data.recent_submissions)} items"),
        check("failed attempts kept", any(s.status != "Accepted" for s in data.recent_submissions),
              str(dict(Counter(s.status for s in data.recent_submissions)))),
        check("submission history reaches the profile total",
              stats.total_submissions is None or len(data.recent_submissions) >= stats.total_submissions,
              f"{len(data.recent_submissions)} stored vs {stats.total_submissions} reported"),
        check("no duplicate submissions",
              len({s.submission_id for s in data.recent_submissions}) == len(data.recent_submissions)),
        check("submission history section did not fail",
              "recent_submissions" not in meta.failed_sections, str(meta.failed_sections)),
        check("calendar present", data.activity is not None and bool(data.activity.daily_counts)),
        check("calendar covers every active year",
              act is not None and set(act.active_years) <= set(years_with_data),
              f"active_years={act.active_years if act else None}, with data={years_with_data}"),
        check("total_active_days == days with activity",
              act is not None and act.total_active_days == sum(1 for v in act.daily_counts.values() if v > 0),
              f"{act.total_active_days if act else None} vs {len(days)}"),
        check("current streak not stale",
              act is not None and (act.current_streak == 0 if expect_zero_streak else True),
              f"streak={act.current_streak if act else None}, last_active={days[-1] if days else None}"),
        check("contest data present",
              stats.contest is not None and "contest" not in meta.failed_sections,
              str(stats.contest.model_dump() if stats.contest else None)),
        check("contest rating <= max_rating",
              stats.contest is None or stats.contest.rating is None
              or (stats.contest.max_rating or 0) >= stats.contest.rating,
              ""),
        check("auth status", meta.auth_status.value == "authenticated", meta.auth_status.value),
        check("solved list complete", meta.solved_problems_status.value == "complete",
              f"{meta.solved_problems_status.value}, expected={meta.solved_problems_expected}"),
        check("solved count == statistics.total_solved", len(solved) == stats.total_solved,
              f"{len(solved)} vs {stats.total_solved}"),
        check("no duplicate solved problems", len(urls) == len(set(urls))),
        check("difficulty split matches statistics",
              (by_diff["easy"], by_diff["medium"], by_diff["hard"])
              == (stats.easy_solved, stats.medium_solved, stats.hard_solved),
              f"fetched={dict(by_diff)}"),
        check("no UNKNOWN difficulty", by_diff["unknown"] == 0),
        check("first/last_submitted_at come from the accepted history",
              not time_mismatches,
              f"{len(time_mismatches)} mismatches"
              + (f"; e.g. {time_mismatches[0]}" if time_mismatches else "")),
        check("all timestamps timezone-aware", all(t is None or t.tzinfo is not None for t in stamps)),
        check("is_complete", meta.is_complete, f"failed_sections={meta.failed_sections}"),
    ]


async def main() -> int:
    settings = get_settings()
    print(f"Username configured : {bool(settings.leetcode_username)} (else detected from the session)")
    print(f"Credentials present : {settings.has_leetcode_credentials}")

    raw: list[dict] = []
    started = time.perf_counter()
    result: dict = {"error": None}

    async with LeetCodeScraper(settings=settings) as scraper:
        original = scraper._client.execute

        async def recording_execute(query, variables=None, authenticated=False, referer=None):
            name = query.split("(")[0].split("{")[0].replace("query", "").strip()
            entry = {"operation": name, "authenticated": authenticated, "variables": variables}
            raw.append(entry)
            try:
                entry["response_data"] = await original(query, variables, authenticated, referer)
            except Exception as exc:  # recorded, then re-raised for the scraper to handle
                entry["error"] = f"{type(exc).__name__}: {exc}"
                raise
            return entry["response_data"]

        scraper._client.execute = recording_execute
        try:
            data = await scraper.fetch_all()
            result["platform_data"] = json.loads(data.model_dump_json())
            result["checks"] = run_checks(data)
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"

    result["elapsed_seconds"] = round(time.perf_counter() - started, 2)
    result["raw_requests"] = raw
    text = json.dumps(result, indent=2, ensure_ascii=False)

    for secret in (
        settings.leetcode_password,
        settings.leetcode_session,
        settings.leetcode_csrf_token,
        settings.leetcode_client_secret,
    ):
        if secret and secret.get_secret_value() and secret.get_secret_value() in text:
            print("ABORTED: output contained a credential value; nothing was written.")
            return 2

    OUTPUT.write_text(text, encoding="utf-8")
    print(f"\nWritten: {OUTPUT}")
    if result["error"]:
        print(f"fetch_all raised: {result['error']}")
        return 1
    for item in result["checks"]:
        print(f"[{'PASS' if item['ok'] else 'FAIL'}] {item['check']}  {item['detail']}")
    for warning in result["platform_data"]["metadata"]["warnings"]:
        print(f"warning: {warning}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))