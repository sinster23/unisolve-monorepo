---
title: AtCoder
parent: Configuration
nav_order: 11
---

# AtCoder

AtCoder only needs your username, with no password or token. UniSolve uses the public API of [AtCoder Problems](https://kenkoooo.com/atcoder/), the community-run service built by kenkoooo, for submission history, solved counts, problem metadata and contest data, and [AtCoder AI Tagged Problems](https://atcoder-ai-tagged-problem.vercel.app/) for AI-generated problem topic tags. Neither service is affiliated with AtCoder or UniSolve.

## Credits

Thanks to [kenkoooo](https://github.com/kenkoooo) and the contributors to [AtCoder Problems](https://github.com/kenkoooo/AtCoderProblems) for providing the public API that makes this integration possible.

Thanks to [vlalit834](https://github.com/vlalit834) for [atcoder_ai_tagged_problem](https://github.com/vlalit834/atcoder_ai_tagged_problem), which provides the public API used to look up AI-generated topic tags for AtCoder problems.

## What you need

Your AtCoder **username**, which is the name shown on your profile.

To find it, open your profile on AtCoder and look at the address. For `atcoder.jp/users/tourist`, the username is `tourist`.

## Set it up

In `.env`:

```
ATCODER_USERNAME=tourist
```

Restart UniSolve after saving.

## What you will see

- Your submissions and solved problems, with AI-generated topic tags where available
- Problems grouped by estimated difficulty, since AtCoder has no easy/medium/hard labels: up to 800 is easy, up to 1600 is medium, and higher is hard. Problems without an estimate are unclassified.
- The number of contests you took part in
- Your activity calendar and current streak, worked out from your submission times

## First run and later runs

The first time, UniSolve reads your whole submission history, which can take a little while if you have many submissions because it waits about one second between requests. After that it only reads what is new since the last time, so it is much faster.

If an update fails partway, UniSolve keeps your previous saved stats unchanged and tries again on the next refresh.

## Common problems

| What you see | What to do |
|--------------|------------|
| No AtCoder tab or data | `ATCODER_USERNAME` is blank. Fill it in and restart. |
| "AtCoder user '...' was not found." | The username is misspelled. Check it against your profile address. |
| "AtCoder rate limit or outage (HTTP ...)." | AtCoder Problems is limiting requests or is down. Wait and try again. |
| "AtCoder API error: ..." | AtCoder Problems reported a problem of its own. Wait and try again. |
| "the stored AtCoder data was not modified" | An update did not finish, so UniSolve kept your previous saved stats. Try again later. |
| Data looks old | Saved stats are refreshed every 24 hours by default. See `DATA_REFRESH_INTERVAL_HOURS` on the [Storage]({{ site.baseurl }}{% link configuration/storage.md %}) page. |
