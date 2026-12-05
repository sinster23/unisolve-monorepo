"""Live check for the CodeChef adapter. Makes real requests (public pages, no login).

Run from apps/backend:

    python -m tests.codechef.live_check [handle] [--max-pages N] [--min-interval SECONDS]

Handle defaults to CODECHEF_USERNAME. By default every page of the submission history
is fetched (--max-pages sets a cap). To test a heavy account (~28 pages) at a safe pace:
    --min-interval 3
Writes tests/codechef/live_output.json (nothing secret: no credentials are used).
"""

import argparse
import asyncio
import json
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import get_settings
from app.models.common import CollectionStatus
from app.scrapers.codechef import CodeChefScraper
from app.scrapers.codechef.client import CodeChefClient

OUTPUT = Path(__file__).with_name("live_output.json")


def check(name: str, ok: bool, detail: str = "", info: bool = False) -> dict:
    """info=True records a fact (shown as INFO, never fails the run)."""
    label = ("INFO " + ("yes" if ok else "no ")) if info else ("PASS" if ok else "FAIL")
    print(f"[{label}] {name}" + (f"  ({detail})" if detail else ""))
    return {"check": name, "ok": True if info else ok, "value": ok, "detail": detail}


class RecordingClient(CodeChefClient):
    """Records every request so the output shows exactly what was fetched."""

    def __init__(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        super().__init__(*args, **kwargs)
        self.raw_requests: list[dict] = []

    async def get_profile_html(self, handle: str) -> str:
        html = await super().get_profile_html(handle)
        self.raw_requests.append({"operation": "profile", "handle": handle, "bytes": len(html)})
        return html

    async def get_recent_submissions(self, handle: str, page: int):  # type: ignore[no-untyped-def]
        payload = await super().get_recent_submissions(handle, page)
        self.raw_requests.append(
            {"operation": "recent_submissions", "page": page, "max_page": payload.get("max_page"),
             "content_bytes": len(payload.get("content", ""))}
        )
        return payload


async def run(handle: str, max_pages: int | None, min_interval: float) -> int:
    settings = get_settings()
    client = RecordingClient(settings, min_interval=min_interval)
    started = time.perf_counter()
    error = None
    data = None
    async with CodeChefScraper(client=client, settings=settings, max_pages=max_pages) as scraper:
        try:
            # Full crawl: do not load or merge the stored Gist snapshot.
            data = await scraper.fetch_all(handle, previous=None)
        except Exception as exc:  # noqa: BLE001 - report, don't crash the check
            error = f"{type(exc).__name__}: {exc}"
    elapsed = round(time.perf_counter() - started, 2)

    checks: list[dict] = []
    if data is None:
        checks.append(check("fetch_all succeeded", False, error or ""))
    else:
        s, m, a = data.statistics, data.metadata, data.activity
        recent_status = Counter(x.status for x in data.recent_submissions)
        ids = [x.submission_id for x in data.recent_submissions]
        days = sorted(a.daily_counts) if a else []
        today = datetime.now(timezone.utc).date()
        stale = bool(days) and days[-1] < today - timedelta(days=2)
        solved_ids = [p.problem_id for p in data.solved_problems]
        stamps = [x.submitted_at for x in data.recent_submissions] + [
            t for p in data.solved_problems for t in (p.first_submitted_at, p.last_submitted_at) if t
        ]
        accepted_by_problem: dict[str, list] = {}
        for sub in data.recent_submissions:
            if sub.status == "Accepted" and sub.submitted_at is not None:
                accepted_by_problem.setdefault(sub.problem_id, []).append(sub.submitted_at)
        first_by_id = {p.problem_id: p.first_submitted_at for p in data.solved_problems}
        last_by_id = {p.problem_id: p.last_submitted_at for p in data.solved_problems}
        first_mismatch = [
            pid for pid, ts in accepted_by_problem.items() if min(ts) != first_by_id.get(pid)
        ]
        last_mismatch = [
            pid for pid, ts in accepted_by_problem.items() if max(ts) != last_by_id.get(pid)
        ]
        missing_dates = [
            p.problem_id
            for p in data.solved_problems
            if p.first_submitted_at is None or p.last_submitted_at is None
        ]
        checks += [
            check("auth status not_required", m.auth_status.value == "not_required", m.auth_status.value),
            check("statistics present", s.total_solved is not None and s.total_solved == len(data.solved_problems), f"total_solved={s.total_solved}, solved_list={len(data.solved_problems)}"),
            check("contest data present", s.contest is not None,
                  str(s.contest.model_dump() if s.contest else None)),
            check("contest rating <= max_rating",
                  s.contest is None or s.contest.rating is None or (s.contest.max_rating or 0) >= s.contest.rating),
            check("recent submissions present", len(data.recent_submissions) > 0, f"{len(data.recent_submissions)} items"),
            check("failed attempts in recent submissions", bool(set(recent_status) - {"Accepted"}), str(dict(recent_status)), info=True),
            check("submission ids unique", len(ids) == len(set(ids))),
            check("activity present", a is not None and a.total_active_days >= 0,
                  f"{len(days)} days, {days[0] if days else None} .. {days[-1] if days else None}"),
            check("current streak not stale", not (a and stale and a.current_streak != 0),
                  f"streak={a.current_streak if a else None}"),
            check("no duplicate solved problems", len(solved_ids) == len(set(solved_ids))),
            check("all timestamps timezone-aware", all(t.tzinfo is not None for t in stamps)),
            check("every solved problem has first/last submitted_at", not missing_dates,
                  f"missing for {missing_dates[:10]}" if missing_dates else ""),
            check("accepted submissions match first_submitted_at", not first_mismatch,
                  f"mismatches: {first_mismatch[:10]}"),
            check("accepted submissions match last_submitted_at", not last_mismatch,
                  f"mismatches: {last_mismatch[:10]}"),
            check("submission history complete", m.solved_problems_status == CollectionStatus.COMPLETE,
                  f"status={m.solved_problems_status.value}, solved list={len(data.solved_problems)}, "
                  f"expected={m.solved_problems_expected}", info=True),
            check("submission totals consistent",
                  s.total_submissions is None or s.total_submissions >= len(data.recent_submissions),
                  f"total_submissions={s.total_submissions}"),
            check("is_complete", m.is_complete, f"failed_sections={m.failed_sections}", info=True),
        ]
        for warning in m.warnings:
            print(f"   warning: {warning}")

    output = {
        "error": error,
        "platform_data": json.loads(data.model_dump_json()) if data else None,
        "checks": checks,
        "elapsed_seconds": elapsed,
        "settings": {"handle": handle, "max_pages": max_pages, "min_interval": min_interval},
        "raw_requests": client.raw_requests,
    }
    OUTPUT.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n{sum(c['ok'] for c in checks)}/{len(checks)} checks passed in {elapsed}s "
          f"({len(client.raw_requests)} requests). Written: {OUTPUT}")
    return 0 if data is not None and all(c["ok"] for c in checks) else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("handle", nargs="?", help="CodeChef handle (default: CODECHEF_USERNAME)")
    parser.add_argument("--max-pages", type=int, default=None)
    parser.add_argument("--min-interval", type=float, default=3.0)
    args = parser.parse_args()
    handle = args.handle or get_settings().codechef_username
    if not handle:
        raise SystemExit("Give a handle or set CODECHEF_USERNAME in .env")
    return asyncio.run(run(handle, args.max_pages, args.min_interval))


if __name__ == "__main__":
    raise SystemExit(main())