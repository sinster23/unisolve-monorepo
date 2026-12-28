---
title: Using the dashboard
nav_order: 4
---

# Using the dashboard

This page explains what you see on the dashboard and what each number means.

1. TOC
{:toc}

## Profile header

The top of the page shows your picture, name, headline and links. They come from `profile.json` and your `.env`. See [Profile setup]({{ site.baseurl }}{% link profile.md %}) to change them.

Beside your details are up to two small tiles:

- **Platforms connected**, for example "3 Platforms Connected". It is worked out for you.
- **Joined**, for example "Joined 2024" with "2+ years" under it. It appears only when you set `joined_year`.

A tile for something you have not set is simply left out.

## Tabs

The dashboard has one **Unified** tab that combines every platform you connected, and one tab for each platform with only that platform's numbers.

Next to the tabs, **Open profile Gist** opens the public Gist where your stats are saved. Each platform tab also has a **Raw snapshot** link that opens that platform's saved data. See [what is in the Gist]({{ site.baseurl }}{% link privacy-and-faq.md %}#what-is-in-the-gist).

Switching tabs is instant. The data is loaded once when the dashboard opens, and switching only changes what is shown.

## Keeping data up to date

Each tab shows when its data was last updated, for example "Updated 3 hours ago". Hover over the small info icon to see the exact time.

Press **Check for updates** to ask UniSolve whether newer data is available. On the Unified tab, **Check all for updates** does this for every platform at once.

This button does not always collect everything again. UniSolve only collects fresh data when the saved data is older than the refresh interval, which is 24 hours by default (see [Storage]({{ site.baseurl }}{% link configuration/storage.md %})). You will see one of these results:

| Message | What it means |
|---------|---------------|
| Already up to date | The saved data is recent enough, so nothing was collected |
| Updated successfully | New data was collected and saved |
| Update rejected | New data was collected but not saved. The reason is shown next to the message. |

If a platform has never been collected, you will see a **Collect snapshot** button instead. Press it to collect the data for the first time.

UniSolve never collects on a schedule. It collects only when someone opens the dashboard or presses one of these buttons, and only if the saved data is old enough. See [How often are my stats updated?]({{ site.baseurl }}{% link privacy-and-faq.md %}#how-often-are-my-stats-updated)

If collecting a platform fails, UniSolve waits 30 minutes by default before trying it again. Pressing the button during that time shows the same error (see [Storage]({{ site.baseurl }}{% link configuration/storage.md %})).

If the check fails, a message says "The update check failed" and your saved numbers stay on screen. See [Troubleshooting]({{ site.baseurl }}{% link troubleshooting.md %}), where you can search for the message.

### Notices

Sometimes a yellow box appears above the numbers.

- **Partial data:** some sections could not be collected, for example because a platform refused too many requests. What was collected is still shown.
- **Collection notes:** the data is complete, but the collection left a remark, such as "0 newly solved problems since ...".

Neither one is an error. If you want to know why a section is missing or what a note means, see [Troubleshooting]({{ site.baseurl }}{% link troubleshooting.md %}).

## The main numbers

These tiles sit at the top of each tab.

| Tile | What it means |
|------|---------------|
| **Problems Conquered** | The number of different problems you have solved |
| **Shots Fired** | Every attempt you made, whether it passed or failed |
| **Bullseyes** | The attempts that were accepted |
| **Hit Rate** | Bullseyes divided by Shots Fired, as a percentage. A higher number means fewer failed attempts. |
| **On Fire** | Your current streak: the days in a row with at least one submission, ending today or yesterday |
| **Blaze Record** | Your longest streak ever, in days |
| **Grind Days** | The number of days on which you made at least one submission |

{: .note }
A tile is left out when a platform gives no data to work it out from, rather than showing a dash or a zero.

### How days are counted

- Days are counted in **UTC**, not your local time. A submission made late at night in your timezone can land on the next day.
- Your streak is not broken if you simply have not submitted yet today. It counts back from yesterday until you do.
- Some platforms, like CSES, do not provide an activity calendar. For those, UniSolve works out your active days from your submission times, and the tiles say "from tracked submissions".

### On the Unified tab

- **Counts are added across platforms.** A problem you solved on two sites counts twice in Problems Conquered.
- **Streaks and Grind Days use all your active days together.** A day on which you submitted on two sites counts once.

{: .tip }
If a number does not match what a platform's own website shows, see [Why do my numbers differ from the website?]({{ site.baseurl }}{% link privacy-and-faq.md %}#why-do-my-numbers-differ-from-the-website)

## Arena (contests)

The Arena section shows contest performance: your rating, your peak rating, how many contests you took part in (**Battles**), and your rank title where the platform has one.

- **A platform appears here only if you have taken part in contests on it.** Platforms with no contests are hidden.
- **Ratings are never added together.** Each site uses its own scale, so they are listed per platform.
- The Unified tab shows the total number of battles across all platforms at the top of the section.

## Analytics

Three cards show how your solving breaks down.

- **Challenge Mix:** your solved problems split into easy, medium and hard. Where a platform does not label difficulty, its problems show as *Unclassified*.
  - **Codeforces** has no difficulty labels, so problems are grouped by rating: up to 1200 is easy, up to 1900 is medium, and higher is hard. Problems without a rating are unclassified.
  - **AtCoder** also has no difficulty labels, so problems are grouped by estimated difficulty: up to 800 is easy, up to 1600 is medium, and higher is hard. Problems without an estimate are unclassified.
  - **DMOJ** also has no difficulty labels, so problems are grouped by points: up to 10 points is easy, up to 20 is medium, and higher is hard. Problems without a point value are unclassified.
- **Top Topics:** the topics you have solved the most, such as Array or Graph. Only platforms that report topics contribute, and a note says which ones.
- **Languages Used:** the share of your solves in each programming language. The top four are listed, and the rest are grouped as *Other*.

## Squad Lineup (Unified tab)

Each platform gets a card showing its share of your total solved problems, with its hit rate and current streak underneath. A platform with no data yet shows "No data yet", and the Unified numbers leave it out.

## Recent activity (Unified tab)

A list of your eight newest submissions across all platforms, each showing the platform's monochrome icon (or its initial letter if the icon could not be loaded). When a platform gave a link for the problem, its title opens the problem in a new tab.

Press **View all submissions →** in the header of this section to open the full [Submissions page](#submissions-page).

## Submissions page

The Submissions page lists every submission UniSolve has saved, from all your platforms, newest first. Open it with **View all submissions →** under Recent activity on the Unified tab. Press **← Back to dashboard** to return.

It uses the data that was already loaded when the dashboard opened, so it opens instantly and makes no new request. The address ends in `#submissions`, so the browser's back button also takes you back.

### Filters

Pick a value in any of these dropdowns to narrow the list. When you use more than one, a submission must match all of them.

| Filter | Choices |
|--------|---------|
| **Platform** | Any platform that has submissions |
| **Result** | All results, **Accepted**, or **Not accepted** |
| **Language** | Any language you used. Names are grouped by family, so "GNU C++17" and "C++ (g++ 9)" both count as C++. |
| **Topic** | Any topic. The list shows a few at a time and has a **search box**: type part of a name, such as `dyn`, to find it without scrolling. |
| **Difficulty** | **Easy**, **Medium**, **Hard** or **Unclassified** |

Above the list, a line such as "12 of 340 submissions" shows how many match. **Clear filters** puts everything back.

### Sorting

**Sort by date** switches between **Newest first** and **Oldest first**.

### Reading the list

Each row shows the platform's icon (or initial letter), the problem title, the platform, the language and when you submitted it. Hover over the time to see the exact date. Under it are a difficulty tag and up to three topic tags (**+2** means two more). On the right is the result: **Accepted**, or the platform's own wording for a failure, such as "Wrong Answer".

**Click a problem title** to open that problem on its platform in a new tab. A title that is not a link means the platform gave no link for it.

The list shows 50 submissions at a time. Press **Show more** to see the next 50.

{: .note }
The page shows the recent submissions each platform provides, not your whole history, so it can have fewer rows than the **Shots Fired** number.

{: .note }
Difficulty and topics come from your solved problems. A submission that cannot be matched to one, such as a failed attempt at a problem you never solved, shows as *Unclassified* and has no topics, so a Topic filter leaves it out. A platform that does not label difficulty also shows *Unclassified*. Submissions with no recorded time are left out of the page.

## Coding Activity calendar

The calendar shows one bubble for each day you were active.

- **Bigger bubble:** more submissions that day.
- **Hover or tap** a day to see its details, such as how many submissions it had and how many passed.
- **Pulsing bubble:** marks your current streak or your busiest day.

### Colors

| Color | Meaning |
|-------|---------|
| Teal | Accepted submissions |
| Pink | Failed submissions |
| Grey | Volume only: the platform told us how many submissions, but not how many passed |

### Controls

- **Show:** choose **All submissions**, or **First accepted only**, which marks only the day you first solved each problem. The second choice appears when UniSolve has that information.
- **Year buttons:** switch to another year.
- **Donut:** each bubble is split into a passed part and a failed part.
- **Pass-rate tint:** each bubble is one color, shaded by how many submissions passed.

A line under the calendar tells you if the pass/fail split is only known for recent days. Older days then show volume only.

## Themes and dark mode

Two controls sit in the top-right corner of the page. They change only how the dashboard looks, never your numbers.

- **Dark mode switch:** a sun and moon switch that flips between light and dark. On your first visit it follows your device's light or dark setting.
- **Themes:** opens a small panel called "Pick a vibe" with seven colour themes: Lavender Haze (the default), Bubblegum Pop, Peach Fizz, Lemon Drop, Matcha Latte, Sea Glass and Cotton Sky. Press one to apply it straight away.

The theme and the light or dark mode are separate choices, so you can combine any theme with either mode.

### Make your own colour

Choose **Custom** in the Themes panel, then slide to pick a base colour. The page previews it as you move. Nothing is kept until you press **Confirm**, and **Cancel** (or Escape) puts back the theme you had before.

Your colour is saved in your browser and is still applied when you come back. Picking a built-in theme does not delete it: press **Custom** again to bring it back.

{: .note }
Your theme, mode and custom colour are remembered by the browser you use, not by UniSolve or in your Gist. A different browser or device starts from the default again. See [Privacy and FAQ]({{ site.baseurl }}{% link privacy-and-faq.md %}).
