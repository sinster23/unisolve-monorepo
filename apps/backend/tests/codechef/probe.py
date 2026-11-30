"""THROWAWAY probe for CodeChef public data. Not part of the adapter.

Goal: find out what a plain, unauthenticated request to a public CodeChef profile
returns, and how that lines up with our common models. It makes ~5 requests per
handle (1.5 s apart), sends NO cookies or credentials, and writes everything it
sees to tests/codechef/probe_output/<handle>/ so we can inspect it afterwards.

Run from apps/backend (use at least one RATED handle and one UNRATED handle):

    python -m tests.codechef.probe <rated_handle> <unrated_handle>

Then send back  tests/codechef/probe_output/report.json  (small) and, if you can,
the  page.html  files. Nothing in the output is secret: no cookies are sent.
"""

import asyncio
import json
import re
import sys
import time
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

BASE = "https://www.codechef.com"
OUT = Path(__file__).with_name("probe_output")
DELAY = 1.5
MAX_SAVE = 300_000  # bytes of any single response written to disk

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# Endpoints other than the profile page. These are GUESSES taken from what
# third-party scrapers use; the point is to record which ones actually answer.
# Add the real ones the script discovers in the page (see "api_paths_seen").
CANDIDATES = [
    ("recent_submissions", "/recent/user?page=0&user_handle={h}"),
    ("contest_list_public", "/api/list/contests/all?sort_by=START&sorting_order=asc&offset=0&mode=all"),
]

BLOCK_MARKERS = (
    "just a moment", "cf-chl", "captcha", "access denied", "attention required",
    "enable javascript and cookies", "request blocked",
)


# ---------------------------------------------------------------- html analysis
def _decode_at(text: str, start: int):
    try:
        value, _ = json.JSONDecoder().raw_decode(text[start:])
        return value
    except ValueError:
        return None


def extract_script_data(soup: BeautifulSoup) -> dict:
    """Find JSON embedded in <script> tags: `var x = [...]`, `window.x = {...}`,
    and <script type="application/json"> blobs. Returns name -> decoded value."""
    found: dict = {}
    pattern = re.compile(r"(?:var|let|const|window\.|this\.)\s*([A-Za-z_$][\w$]*)\s*=\s*(?=[\[{])")
    for index, script in enumerate(soup.find_all("script")):
        text = script.string or script.get_text() or ""
        if not text.strip():
            continue
        if (script.get("type") or "").lower() in ("application/json", "application/ld+json"):
            value = _decode_at(text.strip(), 0)
            if value is not None:
                found[f"<script#{index} type={script.get('type')} id={script.get('id')}>"] = value
            continue
        for match in pattern.finditer(text):
            value = _decode_at(text, match.end())
            if value not in (None, [], {}):
                found.setdefault(match.group(1), value)
    return found


def describe(value) -> dict:
    """Small structural summary of a decoded JSON value (keeps the report short)."""
    if isinstance(value, list):
        sample = value[0] if value else None
        return {"type": "list", "len": len(value), "first": sample, "last": value[-1] if len(value) > 1 else None}
    if isinstance(value, dict):
        return {"type": "dict", "keys": list(value)[:40]}
    return {"type": type(value).__name__, "value": value}


def first_text(soup: BeautifulSoup, selector: str) -> str | None:
    node = soup.select_one(selector)
    return node.get_text(" ", strip=True) if node else None


def analyze_profile(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text("\n", strip=True)

    def rx(pattern: str, flags: int = 0):
        m = re.search(pattern, text, flags)
        return m.group(1) if m else None

    script_data = extract_script_data(soup)

    # Problem codes linked from the page (solved sections link to /problems/CODE).
    problem_links = sorted({
        m.group(1) for a in soup.find_all("a", href=True)
        if (m := re.search(r"/problems/([A-Za-z0-9_]+)", a["href"]))
    })

    # Internal API-looking paths mentioned anywhere in the page source.
    api_paths = sorted(set(re.findall(r"""["'](/(?:api|recent|rankings?|users?)/[\w\-./?=&{}$%+]*)["']""", html)))[:60]

    # Section headings ("Contest Problems", "Practice", ...) with any count in them.
    headings = [h.get_text(" ", strip=True) for h in soup.find_all(["h3", "h4", "h5"])][:40]

    return {
        "title": soup.title.get_text(strip=True) if soup.title else None,
        "visible_fields": {
            "rating_number": first_text(soup, ".rating-number"),
            "stars": first_text(soup, ".rating-star"),
            "rating_header": first_text(soup, ".rating-header"),
            "highest_rating": rx(r"Highest Rating\s*(\d+)"),
            "global_rank": rx(r"(\d+)\s*Global Rank") or rx(r"Global Rank:?\s*(\d+)"),
            "country_rank": rx(r"(\d+)\s*Country Rank"),
            "contests_participated": rx(r"No\. of Contests Participated:\s*(\d+)"),
            "dsa_contests_participated": rx(r"No\. of DSA Contests Participated:\s*(\d+)"),
            "total_problems_solved": rx(r"Total Problems Solved:\s*(\d+)"),
            "has_provisional_marker": "Provisional" in text,
            "has_dsa_rating_block": "DSA Rating" in text,
            "league": rx(r"(\w+ League)"),
        },
        "section_headings": headings,
        "problem_links_count": len(problem_links),
        "problem_links_sample": problem_links[:15],
        "script_data": {name: describe(value) for name, value in script_data.items()},
        "api_paths_seen": api_paths,
        "script_srcs": [s["src"] for s in soup.find_all("script", src=True)][:25],
        "_script_data_full": script_data,  # stripped before the report is written
    }


# --------------------------------------------------------------------- fetching
def looks_blocked(status: int, body: str) -> bool:
    lowered = body[:6000].lower()
    return status in (401, 403, 429, 503) or any(marker in lowered for marker in BLOCK_MARKERS)


async def fetch(client: httpx.AsyncClient, url: str) -> dict:
    started = time.perf_counter()
    try:
        response = await client.get(url)
    except httpx.HTTPError as exc:
        return {"url": url, "error": f"{type(exc).__name__}: {exc}"}
    body = response.text
    return {
        "url": str(response.url),
        "requested": url,
        "status": response.status_code,
        "elapsed_s": round(time.perf_counter() - started, 2),
        "content_type": response.headers.get("content-type"),
        "bytes": len(response.content),
        "blocked_suspected": looks_blocked(response.status_code, body),
        "headers_of_interest": {
            k: v for k, v in response.headers.items()
            if k.lower() in ("server", "cf-ray", "cf-cache-status", "x-powered-by", "retry-after",
                             "x-ratelimit-remaining", "x-ratelimit-limit", "set-cookie-count")
        },
        "_body": body,
    }


def save(path: Path, text: str) -> None:
    path.write_text(text[:MAX_SAVE], encoding="utf-8", errors="replace")


def json_or_none(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return None


# --------------------------------------------------------------- model comparison
def compare_to_model(analysis: dict, rated_hint: bool) -> list[dict]:
    """Which of our common-model fields could this page feed? (Best guess, to be
    confirmed by reading report.json.)"""
    v = analysis["visible_fields"]
    sd = analysis["script_data"]

    def row(field: str, ok: bool, source: str) -> dict:
        return {"model_field": field, "found": bool(ok), "source": source}

    rating_like = [n for n, d in sd.items() if "rating" in n.lower()]
    heat_like = [n for n, d in sd.items() if any(k in n.lower() for k in ("daily", "heat", "submission"))]
    return [
        row("statistics.contest.rating", v["rating_number"], ".rating-number"),
        row("statistics.contest.max_rating", v["highest_rating"], "'Highest Rating' text"),
        row("statistics.contest.rank_title (stars)", v["stars"], ".rating-star"),
        row("statistics.contest.contests_attended", v["contests_participated"] or rating_like,
            "'No. of Contests Participated' / rating-history var"),
        row("statistics.total_solved", v["total_problems_solved"], "'Total Problems Solved' text"),
        row("statistics.easy/medium/hard_solved", False, "not on profile (CodeChef has numeric difficulty only)"),
        row("statistics.language_stats", False, "not seen on profile"),
        row("statistics.topic_stats", False, "not seen on profile"),
        row("solved_problems[] (codes)", analysis["problem_links_count"] > 0, "/problems/<CODE> links"),
        row("recent_submissions[]", False, "see endpoint 'recent_submissions' in report"),
        row("activity.daily_counts (heatmap)", heat_like, f"script vars: {heat_like}"),
        row("contest rating history (per contest)", rating_like, f"script vars: {rating_like}"),
    ]


# ------------------------------------------------------------------------- main
async def probe_handle(client: httpx.AsyncClient, handle: str) -> dict:
    folder = OUT / handle
    folder.mkdir(parents=True, exist_ok=True)
    result: dict = {"handle": handle, "endpoints": []}

    page = await fetch(client, f"{BASE}/users/{handle}")
    body = page.pop("_body", "")
    result["profile_page"] = page
    if body:
        save(folder / "page.html", body)
    if page.get("status") == 200 and body:
        analysis = analyze_profile(body)
        full = analysis.pop("_script_data_full")
        save(folder / "extracted_script_data.json", json.dumps(full, indent=2, ensure_ascii=False))
        result["analysis"] = analysis
        result["model_comparison"] = compare_to_model(analysis, rated_hint=True)
    else:
        print(f"  [{handle}] profile page: status={page.get('status')} error={page.get('error')} "
              f"blocked_suspected={page.get('blocked_suspected')}")

    for name, template in CANDIDATES:
        await asyncio.sleep(DELAY)
        url = BASE + template.format(h=handle)
        ep = await fetch(client, url)
        ep_body = ep.pop("_body", "")
        ep["name"] = name
        parsed = json_or_none(ep_body) if ep_body else None
        ep["is_json"] = parsed is not None
        if isinstance(parsed, dict):
            ep["json_keys"] = list(parsed)[:30]
        elif isinstance(parsed, list):
            ep["json_len"] = len(parsed)
        if ep_body:
            save(folder / f"endpoint_{name}.txt", ep_body)
        result["endpoints"].append(ep)
    return result


def print_summary(results: list[dict]) -> None:
    for r in results:
        print(f"\n=== {r['handle']} ===")
        page = r["profile_page"]
        print(f"profile page: status={page.get('status')} bytes={page.get('bytes')} "
              f"blocked_suspected={page.get('blocked_suspected')} server={page.get('headers_of_interest', {}).get('server')}")
        analysis = r.get("analysis")
        if analysis:
            for key, value in analysis["visible_fields"].items():
                print(f"  {key:28} {value}")
            print(f"  problem links on page        {analysis['problem_links_count']}")
            print(f"  embedded script vars         {list(analysis['script_data'])}")
            print(f"  api paths seen in page       {analysis['api_paths_seen'][:8]}")
            print("  -- model comparison --")
            for row in r["model_comparison"]:
                print(f"  [{'YES' if row['found'] else ' no'}] {row['model_field']:44} {row['source']}")
        for ep in r["endpoints"]:
            print(f"endpoint {ep['name']}: status={ep.get('status')} json={ep.get('is_json')} "
                  f"blocked_suspected={ep.get('blocked_suspected')} error={ep.get('error')}")


async def main(handles: list[str]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    async with httpx.AsyncClient(headers=HEADERS, timeout=20.0, follow_redirects=True) as client:
        for index, handle in enumerate(handles):
            if index:
                await asyncio.sleep(DELAY)
            print(f"probing {handle} ...")
            results.append(await probe_handle(client, handle))

    report = OUT / "report.json"
    report.write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print_summary(results)
    print(f"\nWritten: {report}  (+ per-handle folders with raw responses)")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: python -m tests.codechef.probe <rated_handle> [<unrated_handle> ...]")
    raise SystemExit(asyncio.run(main(sys.argv[1:])))