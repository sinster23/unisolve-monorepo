---
title: Privacy and FAQ
nav_order: 8
---

# Privacy and FAQ

This page explains what UniSolve saves and shares, what your passwords and tokens are used for, and answers common questions.

1. TOC
{:toc}

## What is public

UniSolve saves your stats in a **public GitHub Gist**. Anyone who has the link can read it, and a public Gist also shows up on your public GitHub profile. UniSolve does not make a private copy.

{: .warning }
If you do not want your coding stats to be public, do not use UniSolve.

### What is in the Gist

| File | What it holds |
|------|---------------|
| `<platform>.json` (for example `codeforces.json`) | One file per platform you connected. See the list below. |
| `profile.json` | The profile details you set in [Profile setup]({{ site.baseurl }}{% link profile.md %}): name, headline, bio, location, links and so on. |
| `manifest.json` | A short status list: for each platform, whether the last collection worked, when, and a short error name if it failed. |

A platform file holds:

- Your username on that platform and a link to your profile.
- Your totals, rating, languages and topics.
- The list of problems you solved: title, link, difficulty and dates.
- Your recent submissions: the problem, the result, the language and the time.
- How many submissions you made on each day.
- Notes about the collection, such as sections that could not be collected.

Some of these are only present when UniSolve could collect them. For example, the full solved list on LeetCode needs a password or cookies (see [LeetCode]({{ site.baseurl }}{% link configuration/leetcode.md %})).

### What is never saved

Your **passwords, tokens and cookies are not saved in the Gist**. They stay in your `.env` file. As an extra safeguard, UniSolve scrubs any known secret out of the collection notes before saving them.

{: .tip }
`.env` is excluded from Git by the project, so it is not uploaded if you push your copy of the project. `profile.json` is **not** excluded, because it is meant to be public.

### What stays in your browser

To load faster, the dashboard keeps a temporary copy of your profile, stats and platform icons in your browser's storage. The browser also remembers your theme, your light or dark mode, and your custom colour if you made one (see [Themes and dark mode]({{ site.baseurl }}{% link dashboard.md %}#themes-and-dark-mode)). None of this is sent anywhere. It is only on the device you opened the dashboard on. Clearing the site's data in your browser removes it.

## What your credentials are used for

| Setting | Used for |
|---------|----------|
| `GITHUB_TOKEN` | Creating and editing your Gist, and reading it back. It only needs the `gist` permission. |
| Platform passwords, tokens and cookies | Logging in to that one platform so UniSolve can read **your own** data. They are sent only to that platform's own services. |
| Platform usernames | Finding your public profile on that platform. |

All of these are read from `.env` by the Python part of UniSolve. They are never sent to your browser. The dashboard in your browser reads your Gist straight from GitHub, without any token.

## Deleting your data

1. Open your Gist on [gist.github.com](https://gist.github.com) and delete it.
2. If you set `GITHUB_GIST_ID` in `.env`, remove that line. Otherwise UniSolve reports that the Gist was not found (see [Troubleshooting]({{ site.baseurl }}{% link troubleshooting.md %})).
3. Stop using UniSolve, or it creates a new Gist the next time it saves stats.

Clear the dashboard's site data in your browser to remove its local copy.

## FAQ

### Do I need to connect every platform?

No. Leave the lines for platforms you do not use blank, and they are switched off. You need at least one platform, and a `GITHUB_TOKEN` to save the stats. If nothing is connected, the dashboard says "No platforms configured".

### Do I need a GitHub account?

Yes. UniSolve saves your stats in a Gist, and creating one needs a GitHub token. See [Storage]({{ site.baseurl }}{% link configuration/storage.md %}).

### How often are my stats updated?

Not on a schedule. UniSolve collects data when you open the dashboard or press **Check for updates**, and only if the saved data is older than the refresh interval, which is 24 hours by default. See [Using the dashboard]({{ site.baseurl }}{% link dashboard.md %}).

### Why do my numbers differ from the website?

Here are the usual reasons:

- **The data is up to 24 hours old.** The platform may have changed since the last collection. Press **Check for updates**, then see the previous question.
- **The Unified tab adds platforms together.** A problem you solved on two sites counts twice in **Problems Conquered**.
- **Days are counted in UTC.** A submission late at night in your timezone can land on the next day.
- **Only part of your data was collected.** A **Partial data** box above the numbers means some sections failed, often because a platform limited the requests. Try again later.
- **LeetCode with only a username gives limited data.** The full solved list needs a password or cookies.
- **Difficulty is grouped differently on Codeforces, AtCoder and DMOJ.** They have no easy, medium and hard labels, so UniSolve groups Codeforces by rating, AtCoder by estimated difficulty and DMOJ by points. See [Using the dashboard]({{ site.baseurl }}{% link dashboard.md %}).

If a number is still wrong, open an issue on the [project page](https://github.com/sinster23/unisolve-monorepo/issues). Say which platform it is, and what you expected and what you see.

### A platform tab is missing. Why?

A tab appears only for platforms that have a username or credentials in `.env`. Fill in the line and restart UniSolve. If the tab appears but shows an error, see [Troubleshooting]({{ site.baseurl }}{% link troubleshooting.md %}).

### Can I keep my stats private?

Not with UniSolve as it works today. The Gist is always created as public.

### Is it safe to put my passwords in `.env`?

The file stays on your own computer or server and is excluded from Git. Keep it that way: do not share it, and do not paste it into a message or an issue. If you host UniSolve, protect the host. See [Hosting]({{ site.baseurl }}{% link hosting.md %}).

### Can others see my dashboard?

On your own computer, the dashboard is only for you. If you host UniSolve on a server, anyone who can reach its address can see it, because UniSolve has no login. See [Hosting]({{ site.baseurl }}{% link hosting.md %}).

### Do I have to host it?

No. You can run it on your own computer whenever you want to look at your stats. Hosting is only for reaching it from anywhere.

### Is UniSolve affiliated with these platforms?

No. UniSolve is an independent open-source project and is not affiliated with, endorsed by, or sponsored by any of the supported coding platforms or GitHub. All trademarks belong to their respective owners. Review each platform's Terms of Service independently before using UniSolve with your account.
