"""THROWAWAY probe #2 for CodeChef. Builds on tests/codechef/probe.py (must be present).

Questions this answers before we write the adapter:
  1. Does /recent/user list FAILED attempts too, or only accepted ones? What do other
     result values look like? How do the paging numbers (max_page, page index) work?
  2. Does the full submission history reconcile with the profile's "Total Problems
     Solved" and with the heatmap (so which one should feed `activity`)?
  3. Are the submission timestamps IST? (checked against contest windows)
  4. Is there a per-problem endpoint giving title / difficulty rating / tags?
     (needed for SolvedProblem.title, .difficulty, .topics and statistics.topic_stats)
  5. What do an unrated user, a DSA-active user and a nonexistent handle look like?
  6. Does paging ~30 requests in a row get rate limited?

Run from apps/backend:

    python -m tests.codechef.probe2 --heavy <handle with many submissions> \
        [--unrated <handle>] [--dsa <handle>] [--bad <nonexistent handle>] [--max-pages 40]

~40 requests, 1 s apart (about a minute). No cookies or credentials are sent.
Send back tests/codechef/probe_output/v2/report2.json (and the small raw files next to it).
"""

import argparse
import asyncio
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from tests.codechef.probe import BASE, HEADERS, analyze_profile, describe, fetch, save

OUT = Path(__file__).with_name("probe_output") / "v2"
IST = timezone(timedelta(hours=5, minutes=30))
DELAY = 1.0
DEFAULT_BAD_HANDLE = "zz_no_such_user_probe_000"


# ------------------------------------------------------------ submissions parsing
def parse_submission_rows(content_html: str) -> list[dict]:
    """Parse the HTML table inside the /recent/user JSON ("content" field)."""
    soup = BeautifulSoup(content_html, "html.parser")
    rows: list[dict] = []
    for tr in soup.select("table.dataTable tbody tr"):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 5:
            continue
        time_raw = (tds[0].get("title") or "").strip()
        link = tds[1].find("a")
        href = link.get("href") if link else None
        m = re.match(r"^/([^/]+)/problems/([^/?#]+)", href or "")
        contest = m.group(1) if m else None
        code = (tds[1].get("title") or tds[1].get_text(strip=True)).strip()
        result_span = tds[2].find("span", attrs={"title": True})
        sol = tds[4].find("a", href=True)
        sol_match = re.search(r"/viewsolution/(\d+)", sol["href"]) if sol else None
        try:
            when = datetime.strptime(time_raw, "%I:%M %p %d/%m/%y")
        except ValueError:
            when = None
        rows.append({
            "time_raw": time_raw,
            "naive_time": when.isoformat() if when else None,
            "problem_code": code,
            "contest_prefix": contest,  # None => plain /problems/CODE (practice)
            "href": href,
            "result": result_span.get("title") if result_span else None,
            "score_text": (tds[2].get("title") or "").strip(),
            "language": (tds[3].get("title") or tds[3].get_text(strip=True)).strip(),
            "solution_id": sol_match.group(1) if sol_match else None,
        })
    return rows


def ist_datetime(row: dict) -> datetime | None:
    return datetime.fromisoformat(row["naive_time"]).replace(tzinfo=IST) if row["naive_time"] else None


async def fetch_all_submission_pages(client: httpx.AsyncClient, handle: str, max_pages: int) -> dict:
    """Walk /recent/user pages 0.. until max_page, then probe page == max_page (off-by-one)."""
    info: dict = {"pages": [], "stopped_reason": None, "rows": []}
    max_page = None
    page = 0
    while True:
        if max_page is not None and page >= min(max_page, max_pages):
            break
        await asyncio.sleep(DELAY)
        url = f"{BASE}/recent/user?page={page}&user_handle={handle}"
        resp = await fetch(client, url)
        body = resp.pop("_body", "")
        entry = {"page": page, "status": resp.get("status"), "bytes": resp.get("bytes"),
                 "blocked_suspected": resp.get("blocked_suspected"), "error": resp.get("error")}
        if resp.get("status") != 200 or resp.get("blocked_suspected"):
            info["stopped_reason"] = f"page {page}: status={resp.get('status')} error={resp.get('error')}"
            info["pages"].append(entry)
            if resp.get("headers_of_interest"):
                info["last_headers"] = resp["headers_of_interest"]
            break
        try:
            payload = json.loads(body)
        except ValueError:
            info["stopped_reason"] = f"page {page}: not JSON"
            info["pages"].append(entry)
            break
        max_page = payload.get("max_page", max_page)
        rows = parse_submission_rows(payload.get("content", ""))
        entry["rows"] = len(rows)
        entry["max_page"] = max_page
        info["pages"].append(entry)
        info["rows"].extend({**r, "page": page} for r in rows)
        if page in (0, (max_page or 1) - 1):
            save(OUT / f"submissions_page_{page}.json", body)
        if not rows:
            info["stopped_reason"] = f"page {page} returned no rows"
            break
        page += 1
    info["max_page_reported"] = max_page
    info["fetched_all_pages"] = max_page is not None and page >= max_page and info["stopped_reason"] is None

    # off-by-one check: what does page == max_page return?
    if max_page is not None and info["stopped_reason"] is None:
        await asyncio.sleep(DELAY)
        resp = await fetch(client, f"{BASE}/recent/user?page={max_page}&user_handle={handle}")
        body = resp.pop("_body", "")
        try:
            extra_rows = len(parse_submission_rows(json.loads(body).get("content", "")))
        except ValueError:
            extra_rows = None
        info["page_equal_max_page"] = {"status": resp.get("status"), "rows": extra_rows}
    return info


# ----------------------------------------------------------------- reconciliation
def parse_heat_date(text: str) -> date | None:
    try:
        y, m, d = (int(x) for x in text.split("-"))
        return date(y, m, d)
    except ValueError:
        return None


def summarize_submissions(rows: list[dict]) -> dict:
    results = Counter(r["result"] for r in rows)
    accepted = [r for r in rows if r["result"] == "accepted"]
    unique_codes = {r["problem_code"] for r in rows}
    unique_accepted = {r["problem_code"] for r in accepted}
    per_language: dict[str, set] = defaultdict(set)
    for r in accepted:
        per_language[r["language"]].add(r["problem_code"])
    times = [t for t in (ist_datetime(r) for r in rows) if t]
    non_accepted_samples = [
        {k: r[k] for k in ("result", "score_text", "problem_code", "time_raw")}
        for r in rows if r["result"] != "accepted"
    ][:10]
    return {
        "rows_total": len(rows),
        "result_values": dict(results),
        "score_text_values_top": Counter(r["score_text"] for r in rows).most_common(8),
        "non_accepted_samples": non_accepted_samples,
        "unique_problem_codes": len(unique_codes),
        "unique_accepted_problem_codes": len(unique_accepted),
        "accepted_unique_by_language": {k: len(v) for k, v in per_language.items()},
        "rows_with_solution_id": sum(1 for r in rows if r["solution_id"]),
        "rows_without_solution_id": sum(1 for r in rows if not r["solution_id"]),
        "rows_contest_scoped": sum(1 for r in rows if r["contest_prefix"]),
        "rows_practice_scoped": sum(1 for r in rows if not r["contest_prefix"]),
        "earliest_ist": min(times).isoformat() if times else None,
        "latest_ist": max(times).isoformat() if times else None,
        "duplicate_rows_same_time_and_code": sum(
            c - 1 for c in Counter((r["time_raw"], r["problem_code"]) for r in rows).values() if c > 1
        ),
    }


def compare_heatmap(heat: list[dict], rows: list[dict]) -> dict:
    per_day_all = Counter(t.date() for t in (ist_datetime(r) for r in rows) if t)
    per_day_acc = Counter(t.date() for r in rows if r["result"] == "accepted" and (t := ist_datetime(r)))
    heat_days = {parse_heat_date(h["date"]): h["value"] for h in heat}
    heat_days.pop(None, None)
    verdicts = Counter()
    mismatches = []
    for day, value in sorted(heat_days.items()):
        a, c = per_day_all.get(day, 0), per_day_acc.get(day, 0)
        if value == a == c:
            verdicts["equals_all_and_accepted (indistinguishable)"] += 1
        elif value == a:
            verdicts["equals_all_submissions_only"] += 1
        elif value == c:
            verdicts["equals_accepted_only"] += 1
        else:
            verdicts["matches_neither"] += 1
            if len(mismatches) < 8:
                mismatches.append({"day": str(day), "heatmap": value, "all": a, "accepted": c})
    lo, hi = (min(heat_days), max(heat_days)) if heat_days else (None, None)
    missing = sorted(
        str(d) for d in per_day_all if lo and lo <= d <= hi and d not in heat_days
    )[:15]
    submissions_before_heatmap = sum(1 for d in per_day_all if lo and d < lo)
    return {
        "heatmap_days": len(heat_days),
        "heatmap_first": str(lo), "heatmap_last": str(hi),
        "per_day_verdicts": dict(verdicts),
        "mismatch_samples": mismatches,
        "days_with_submissions_missing_from_heatmap (inside its window)": missing,
        "submission_days_before_heatmap_window": submissions_before_heatmap,
    }


def check_timezone(rows: list[dict], all_rating: list[dict]) -> dict:
    """Contest submissions should fall inside [end-4h, end+10min] of the contest end time
    (end_date from the profile's rating history, which is IST). Compare IST vs UTC reading."""
    ends = {}
    for entry in all_rating:
        try:
            ends[entry["code"]] = datetime.strptime(entry["end_date"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
        except (KeyError, ValueError):
            pass
    inside = Counter()
    checked = 0
    for r in rows:
        end = ends.get(r["contest_prefix"] or "")
        if not end or not r["naive_time"]:
            continue
        checked += 1
        naive = datetime.fromisoformat(r["naive_time"])
        for label, tz in (("as_IST", IST), ("as_UTC", timezone.utc)):
            when = naive.replace(tzinfo=tz)
            if end - timedelta(hours=4) <= when <= end + timedelta(minutes=10):
                inside[label] += 1
    return {"contest_rows_checked": checked, "inside_contest_window": dict(inside)}


# ------------------------------------------------------------- problem details
def shape(obj, depth: int = 2):
    if isinstance(obj, dict):
        return {k: (shape(v, depth - 1) if depth > 0 else type(v).__name__) for k, v in list(obj.items())[:40]}
    if isinstance(obj, list):
        return [shape(obj[0], depth - 1)] if obj and depth > 0 else f"list[{len(obj)}]"
    return obj if isinstance(obj, (int, float, bool)) or obj is None else str(obj)[:60]


async def probe_problem_details(client: httpx.AsyncClient, rows: list[dict]) -> list[dict]:
    picks: list[dict] = []
    contest_row = next((r for r in rows if r["contest_prefix"]), None)
    practice_row = next((r for r in rows if not r["contest_prefix"]), None)
    for row in (contest_row, practice_row):
        if row and row not in picks:
            picks.append(row)
    out = []
    for row in picks:
        code, contest = row["problem_code"], row["contest_prefix"]
        urls = [f"{BASE}/api/contests/PRACTICE/problems/{code}"]
        if contest:
            urls.append(f"{BASE}/api/contests/{contest}/problems/{code}")
        urls.append(f"{BASE}/problems/{code}")
        for url in urls:
            await asyncio.sleep(DELAY)
            resp = await fetch(client, url)
            body = resp.pop("_body", "")
            entry = {"code": code, "url": url, "status": resp.get("status"),
                     "content_type": resp.get("content_type"), "bytes": resp.get("bytes"),
                     "blocked_suspected": resp.get("blocked_suspected")}
            parsed = None
            try:
                parsed = json.loads(body) if body else None
            except ValueError:
                pass
            if parsed is not None:
                entry["json_shape"] = shape(parsed)
                flat = json.dumps(parsed).lower()
                entry["mentions"] = {k: (k in flat) for k in ("difficulty", "tags", "problem_name", "name", "rating", "author")}
            elif body:
                soup = BeautifulSoup(body, "html.parser")
                text = soup.get_text(" ", strip=True)
                entry["html_title"] = soup.title.get_text(strip=True) if soup.title else None
                entry["difficulty_text"] = (re.search(r"Difficulty[^A-Za-z0-9]{0,5}[\w \-:]{0,30}", text) or [None])[0]
                entry["tag_hint"] = (re.search(r"(Tags?|Topics?)[: ][\w ,\-]{0,80}", text) or [None])[0]
            if body:
                safe = re.sub(r"[^A-Za-z0-9]+", "_", url.replace(BASE, ""))[:80]
                save(OUT / f"details_{safe}.txt", body)
            out.append(entry)
    return out


# --------------------------------------------------------------------- profiles
async def probe_profile(client: httpx.AsyncClient, handle: str, label: str) -> dict:
    await asyncio.sleep(DELAY)
    resp = await fetch(client, f"{BASE}/users/{handle}")
    body = resp.pop("_body", "")
    result: dict = {"label": label, "handle": handle, "status": resp.get("status"),
                    "final_url": resp.get("url"), "bytes": resp.get("bytes"),
                    "blocked_suspected": resp.get("blocked_suspected"), "error": resp.get("error")}
    folder = OUT / label
    folder.mkdir(parents=True, exist_ok=True)
    if body:
        save(folder / "page.html", body)
        soup = BeautifulSoup(body, "html.parser")
        result["title"] = soup.title.get_text(strip=True) if soup.title else None
        result["text_head"] = soup.get_text(" ", strip=True)[:240]
    if resp.get("status") == 200 and body and handle.lower() in (resp.get("url") or "").lower():
        analysis = analyze_profile(body)
        full = analysis.pop("_script_data_full")
        save(folder / "extracted_script_data.json", json.dumps(full, indent=2, ensure_ascii=False))
        result["visible_fields"] = analysis["visible_fields"]
        result["script_vars"] = {k: describe(v) for k, v in full.items()}
        result["_all_rating"] = full.get("all_rating") or []
        result["_heat"] = full.get("userDailySubmissionsStats") or []
    return result


# ------------------------------------------------------------------------- main
async def main(args: argparse.Namespace) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    report: dict = {"args": vars(args)}
    async with httpx.AsyncClient(headers=HEADERS, timeout=20.0, follow_redirects=True) as client:
        print(f"[1/5] profile of heavy handle {args.heavy}")
        heavy = await probe_profile(client, args.heavy, "heavy")
        all_rating, heat = heavy.pop("_all_rating", []), heavy.pop("_heat", [])
        report["heavy_profile"] = heavy

        print(f"[2/5] paging submissions (cap {args.max_pages} pages, {DELAY}s apart) ...")
        subs = await fetch_all_submission_pages(client, args.heavy, args.max_pages)
        rows = subs.pop("rows")
        save(OUT / "submissions_parsed.json", json.dumps(rows, indent=1))
        report["submissions_paging"] = subs
        report["submissions_summary"] = summarize_submissions(rows)

        total_solved = (heavy.get("visible_fields") or {}).get("total_problems_solved")
        report["reconciliation"] = {
            "profile_total_problems_solved": total_solved,
            "submissions_unique_accepted_codes": report["submissions_summary"]["unique_accepted_problem_codes"],
            "submissions_unique_codes_any_result": report["submissions_summary"]["unique_problem_codes"],
            "paging_complete": subs.get("fetched_all_pages"),
        }
        report["heatmap_vs_submissions"] = compare_heatmap(heat, rows)
        report["timezone_check"] = check_timezone(rows, all_rating)

        print("[3/5] per-problem endpoints (title / difficulty / tags?) ...")
        report["problem_details"] = await probe_problem_details(client, rows)

        print("[4/5] edge-case profiles ...")
        report["edge_profiles"] = []
        for label, handle in (("unrated", args.unrated), ("dsa", args.dsa), ("bad", args.bad)):
            if handle:
                prof = await probe_profile(client, handle, label)
                prof.pop("_all_rating", None)
                prof.pop("_heat", None)
                report["edge_profiles"].append(prof)

    print("[5/5] writing report")
    (OUT / "report2.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

    s = report["submissions_summary"]
    print("\n=== SUBMISSIONS ===")
    print(f"pages: reported max_page={subs.get('max_page_reported')}, complete={subs.get('fetched_all_pages')}, "
          f"stopped={subs.get('stopped_reason')}, page==max_page -> {subs.get('page_equal_max_page')}")
    print(f"rows={s['rows_total']} results={s['result_values']}")
    print(f"unique codes={s['unique_problem_codes']} unique accepted={s['unique_accepted_problem_codes']} "
          f"(profile says {total_solved})")
    print(f"without solution id: {s['rows_without_solution_id']} / {s['rows_total']}")
    print(f"timezone check: {report['timezone_check']}")
    print(f"heatmap vs submissions: {report['heatmap_vs_submissions']['per_day_verdicts']}")
    print("\n=== PROBLEM DETAIL ENDPOINTS ===")
    for d in report["problem_details"]:
        print(f"{d['status']} {d['url'].replace(BASE, '')} json={'json_shape' in d} "
              f"{d.get('mentions') or d.get('difficulty_text') or ''}")
    print("\n=== EDGE PROFILES ===")
    for p in report["edge_profiles"]:
        print(f"{p['label']}: status={p['status']} final={p['final_url']} title={p.get('title')}")
        print(f"   fields={p.get('visible_fields')}")
        print(f"   script vars={list((p.get('script_vars') or {}).keys())}")
    print(f"\nWritten: {OUT / 'report2.json'}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--heavy", required=True, help="handle with many submissions (e.g. your own)")
    parser.add_argument("--unrated", help="handle that never took a rated contest")
    parser.add_argument("--dsa", help="handle with an ACTIVE DSA (Monday Munch) rating")
    parser.add_argument("--bad", default=DEFAULT_BAD_HANDLE, help="handle that does not exist")
    parser.add_argument("--max-pages", type=int, default=40)
    raise SystemExit(asyncio.run(main(parser.parse_args())))