"""One-shot live check for the NeetCode adapter.

Reads NEETCODE_REFRESH_TOKEN (or NEETCODE_ID_TOKEN) from the root .env or the
environment, runs fetch_all(), and writes everything needed for verification to
tests/neetcode/live_output.json:

  - the normalized PlatformData
  - the raw (pre-normalization) fetch: streak, profile, catalog, per-day activity,
    failures and warnings
  - a log of every HTTP request made (URL, status, timing, start offset; no bodies,
    no headers, no tokens)
  - peak number of requests in flight (proves the day crawl really ran in parallel)
  - automatic consistency checks

Run from apps/backend:   python -m tests.neetcode.live_check
Token values are never written; the script aborts if they would be.
"""

import asyncio
import json
import time
from pathlib import Path

from app.config import get_settings
from app.scrapers.neetcode.client import NeetCodeConfig
from app.scrapers.neetcode.scraper import NeetCodeScraper

OUTPUT = Path(__file__).with_name("live_output.json")


def peak_concurrency(requests: list[dict]) -> int:
    events = []
    for r in requests:
        if "start" in r and "seconds" in r:
            events.append((r["start"], 1))
            events.append((r["start"] + r["seconds"], -1))
    peak = cur = 0
    for _, delta in sorted(events, key=lambda e: (e[0], e[1])):
        cur += delta
        peak = max(peak, cur)
    return peak


def run_checks(data, raw, peak: int) -> list[dict]:
    stats, solved, meta = data.statistics, data.solved_problems, data.metadata
    subs = data.recent_submissions
    keys = [p.problem_id or p.title for p in solved]
    stamps = [s.submitted_at for s in subs]
    dated = [t for t in stamps if t]
    newest_first = all(a >= b for a, b in zip(dated, dated[1:]))
    act = data.activity
    raw_sub_total = sum(len(d.submissions) for d in raw["daily"].values()) if raw else None
    raw_accepted = sum(
        1 for d in raw["daily"].values() for s in d.submissions if s.status == "Accepted"
    ) if raw else None
    streak = raw["streak"] if raw else None
    activity_sum = sum(c.count for c in streak.activity_by_date.values()) if streak else None

    def check(name: str, ok: bool, detail: str = "") -> dict:
        return {"check": name, "ok": bool(ok), "detail": detail}

    bad_order = [
        p.problem_id
        for p in solved
        if p.first_submitted_at and p.last_submitted_at and p.first_submitted_at > p.last_submitted_at
    ]
    unknown_diff = [p.problem_id for p in solved if p.difficulty.value == "unknown"]

    return [
        check("auth status", meta.auth_status.value == "authenticated", meta.auth_status.value),
        check("profile url present", data.profile_url is not None, str(data.profile_url)),
        check("solved list complete", meta.solved_problems_status.value == "complete",
              f"{meta.solved_problems_status.value}, expected={meta.solved_problems_expected}"),
        check("expected total known", meta.solved_problems_expected is not None,
              str(meta.solved_problems_expected)),
        check("solved count == statistics.total_solved", len(solved) == stats.total_solved,
              f"{len(solved)} vs {stats.total_solved}"),
        check("solved count == expected", len(solved) == meta.solved_problems_expected,
              f"{len(solved)} vs {meta.solved_problems_expected}"),
        check("no duplicate solved problems", len(keys) == len(set(keys))),
        check("every solved problem has first_submitted_at",
              all(p.first_submitted_at is not None for p in solved)),
        check("every solved problem has last_submitted_at",
              all(p.last_submitted_at is not None for p in solved)),
        check("first_submitted_at <= last_submitted_at", not bad_order, f"violations: {bad_order[:10]}"),
        check("no unknown difficulty", not unknown_diff, f"unknown for {unknown_diff[:10]}"),
        check("difficulty buckets sum to total",
              (stats.easy_solved or 0) + (stats.medium_solved or 0) + (stats.hard_solved or 0)
              == stats.total_solved),
        check("submissions == raw submissions", raw_sub_total == len(subs),
              f"{len(subs)} vs {raw_sub_total}"),
        check("total_submissions == len(submissions)", stats.total_submissions == len(subs)),
        check("accepted_submissions == raw accepted", stats.accepted_submissions == raw_accepted,
              f"{stats.accepted_submissions} vs {raw_accepted}"),
        check("accepted_submissions == sum(activityByDate)",
              activity_sum is not None and stats.total_submissions == activity_sum,
              f"{stats.total_submissions} vs {activity_sum}"),
        check("submission ids unique", len({s.submission_id for s in subs}) == len(subs)),
        check("submissions newest first", newest_first),
        check("all timestamps timezone-aware", all(t is None or t.tzinfo is not None for t in stamps)),
        check("language stats <= total submissions", sum(stats.language_stats.values()) <= len(subs),
              str(stats.language_stats)),
        check("activity present", act is not None and act.total_active_days == len(act.daily_counts),
              f"active_days={act.total_active_days if act else None}, "
              f"streak={act.current_streak if act else None}"),
        check("requests ran in parallel", len(subs) < 2 or peak > 1, f"peak in flight={peak}"),
        check("is_complete", meta.is_complete, f"failed_sections={meta.failed_sections[:10]}"),
    ]


async def main() -> int:
    settings = get_settings()
    cfg = NeetCodeConfig.from_settings(settings)
    print(f"Refresh token configured : {bool(cfg.refresh_token)}")
    print(f"ID token configured      : {bool(cfg.id_token)}")
    print(f"Concurrency              : {cfg.concurrency}")
    if not cfg.has_credentials:
        print(
            "[FAIL] No NeetCode credential. Set NEETCODE_REFRESH_TOKEN in the root .env "
            "(IndexedDB -> firebaseLocalStorageDb -> stsTokenManager.refreshToken)."
        )
        return 2

    requests: list[dict] = []
    captured: dict = {}
    started = time.perf_counter()
    result: dict = {"error": None}
    secrets: list[str] = [v for v in (cfg.refresh_token, cfg.id_token) if v and len(v) >= 16]

    async with NeetCodeScraper(settings=settings) as scraper:
        http = scraper._client._http
        original_request = http.request

        async def recording_request(method, url, *args, **kwargs):
            # Only method, URL and timing are logged: never headers (tokens) or bodies.
            entry = {"method": method, "url": str(url), "start": round(time.perf_counter() - started, 3)}
            requests.append(entry)
            t0 = time.perf_counter()
            try:
                resp = await original_request(method, url, *args, **kwargs)
            except Exception as exc:  # recorded, then re-raised for the scraper to handle
                entry["error"] = type(exc).__name__
                raise
            finally:
                entry["seconds"] = round(time.perf_counter() - t0, 3)
            entry["status"] = resp.status_code
            return resp

        original_fetch_daily = scraper.fetch_daily

        async def capturing_fetch_daily(days):
            daily, failures = await original_fetch_daily(days)
            captured["raw"] = {
                "streak": scraper._last_streak,
                "profile": scraper._last_profile,
                "daily": daily,
                "failures": failures,
            }
            return daily, failures

        http.request = recording_request
        scraper.fetch_daily = capturing_fetch_daily
        try:
            data = await scraper.fetch_all()
            result["platform_data"] = json.loads(data.model_dump_json())
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"

    raw = captured.get("raw")
    peak = peak_concurrency(requests)
    if "platform_data" in result and raw is not None:
        from app.models.common import PlatformData

        result["checks"] = run_checks(PlatformData.model_validate(result["platform_data"]), raw, peak)
    elif "platform_data" in result:
        result["checks"] = []

    result["elapsed_seconds"] = round(time.perf_counter() - started, 2)
    result["request_count"] = len(requests)
    result["peak_requests_in_flight"] = peak
    result["requests"] = requests
    if raw is not None:
        result["raw_fetch"] = {
            "failures": raw["failures"],
            "streak": raw["streak"].model_dump() if raw["streak"] else None,
            "profile": raw["profile"].model_dump() if raw["profile"] else None,
            "daily": {k: v.model_dump() for k, v in raw["daily"].items()},
        }
    text = json.dumps(result, indent=2, ensure_ascii=False)

    for secret in secrets:
        if secret and secret in text:
            print("ABORTED: output contained a credential value; nothing was written.")
            return 2

    OUTPUT.write_text(text, encoding="utf-8")
    print(f"\nWritten: {OUTPUT}")
    print(f"{len(requests)} requests, peak in flight {peak}, {result['elapsed_seconds']}s")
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
