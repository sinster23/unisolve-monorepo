---
title: Architecture
parent: Developer guide
nav_order: 1
---

# Architecture

UniSolve is one repository with a Python backend and a Next.js frontend. It has no database. Your stats are kept in a public GitHub Gist.

1. TOC
{:toc}

## Repository layout

| Path | What is in it |
|------|---------------|
| `apps/backend` | The FastAPI application and its tests |
| `apps/frontend` | The Next.js dashboard, built as static files |
| `bruno` | The API test collection. See [API tests (Bruno)]({{ site.baseurl }}{% link developer/api-tests.md %}). |
| `docs` | This documentation site |
| `profile.json` | Public profile details, committed to the repository |
| `.env` | Your settings and secrets. Not committed. |

## Development and production

In development, two processes run side by side, both started by `npm run dev`:

- Next.js on port 3000
- Uvicorn (FastAPI) on port 8000

The frontend calls the backend through a configurable base URL, and the backend only accepts browser requests from the origins listed in `CORS_ORIGINS`. The default allows `http://localhost:3000` and `http://127.0.0.1:3000`.

In production, `npm run build` exports the frontend to `apps/frontend/out`, and `npm start` runs FastAPI alone. FastAPI serves the API under `/api` and the exported files at `/`, from one app on one port. The API routes are registered before the static files, so `/api/*` is never swallowed by the frontend. If `apps/frontend/out` does not exist, `/` returns a short message saying the backend is running. See [Hosting]({{ site.baseurl }}{% link hosting.md %}) for running it for real.

## Backend

All backend code is under `apps/backend/app`.

| Folder or file | Role |
|----------------|------|
| `main.py` | Creates the app, adds CORS, health checks, the API router and the static frontend |
| `config.py` | Reads settings from the `.env` file in the repository root |
| `api/` | The HTTP routes and their response models |
| `services/` | The refresh service, the adapter registry and the locks |
| `scrapers/<platform>/` | One adapter per platform |
| `models/common.py` | The platform-independent data models every adapter returns |
| `storage/` | `GistStore`: saving and loading snapshots, and the rules about what may be saved |
| `tools/github_gist/` | A small client for the GitHub Gist API |
| `owner.py` | Loads `profile.json` and the `PROFILE_*` overrides |
| `platform_icons.py` | Maps each platform key to its full icon SVG URL |

### API routes

| Route | What it does |
|-------|--------------|
| `GET /api/health` | Returns `{"status": "ok"}`. `/health` also works for uptime probes. |
| `GET /api/profile` | Returns the Gist link, `configured_platforms` (each configured platform key mapped to its icon SVG URL, or `""` when unmapped), and your profile details. It creates the Gist if there is none yet, and copies `profile.json` into it when it changed. |
| `POST /api/refresh/{platform}` | Refreshes one platform if its saved data is stale, and links to its Gist file. The snapshot is included only when the refresh saved new data (`updated: true`); otherwise `snapshot` is `null`. |

A refresh answers `404` for an unsupported platform, `409` for a platform that has nothing configured in `.env`, and `502` when the platform fails or the Gist cannot be saved.

### The refresh flow

`RefreshService` decides what happens when a refresh is requested. There is one instance per process.

1. It loads the stored snapshot for the platform. `GistStore` caches loaded snapshots in memory for `DATA_REFRESH_INTERVAL_HOURS`, so repeated refresh requests within that window do not download the Gist again. Writes invalidate the cache. If the snapshot is younger than `DATA_REFRESH_INTERVAL_HOURS` (24 by default), the refresh stops with status `fresh` and scrapes nothing.
2. Otherwise it checks `manifest.json`. If the last attempt failed less than `FAILURE_RETRY_MINUTES` ago (30 by default), it returns `failed` with the recorded error and scrapes nothing. Because the manifest is in the Gist, this cooldown also holds across serverless instances. If there is no cooldown, it runs the adapter. Concurrent requests for the same platform in one process share one scrape, but requests that arrive together at different instances can each start one.
3. If the adapter raises one of its own errors, or times out, the status is `failed`. The failure is recorded in `manifest.json` as a short name only, and the stored snapshot is left untouched.
4. If the adapter succeeds, any known secret is scrubbed out of its warnings, because they end up in a public Gist.
5. `GistStore` then decides whether to keep the result. A complete snapshot is saved (`refreshed`). A partial one is `rejected` unless `ALLOW_PARTIAL_SNAPSHOTS` is on, and a complete snapshot is never replaced by a partial one.

Problems with the Gist or with an unexpected exception are not swallowed: they propagate, and the route turns storage problems into `502`.

Nothing runs on a timer. A refresh happens only when the dashboard asks for one.

### Adapters and the registry

`services/registry.py` finds adapters by itself. It looks at every package under `app/scrapers` and registers the ones that follow the convention described in [Adding a platform]({{ site.baseurl }}{% link developer/adding-a-platform.md %}). The folder name becomes the platform key, which is also the API path (`/api/refresh/codeforces`) and the Gist file name (`codeforces.json`).

`models/common.py` holds the shared models. Each adapter turns its platform's own responses into `PlatformData`, and that is the only shape the rest of the system knows. A value of `None` means the platform did not provide it, which is different from zero.

## The Gist

`GistStore` keeps one public Gist, found by its description (`GITHUB_GIST_NAME`) or by `GITHUB_GIST_ID` when you set it. It holds:

- `<platform>.json`: one snapshot per platform
- `profile.json`: the owner's public details
- `manifest.json`: for each platform, the last attempt, whether it worked and a short error name

See [Privacy and FAQ]({{ site.baseurl }}{% link privacy-and-faq.md %}#what-is-in-the-gist) for what a snapshot contains.

## Frontend

The frontend is a Next.js app with static export, written in TypeScript. It has no code that is specific to one platform:

- It asks `GET /api/profile` which platforms are configured (and their icon SVG URLs), and builds the tabs from those keys.
- In Recent Activity and Submissions rows, it downloads each platform's base SVG once, caches it in memory and `localStorage` (`lib/svg-cache.ts`), and renders it monochrome with a CSS mask (`--sk-ink`) so theme and light/dark switches never re-fetch; missing URLs and failed fetches fall back to the platform's initial letter.
- It reads the snapshots from the Gist straight from GitHub, without a token, and keeps a copy in the browser's storage so the page loads fast.
- It calls `POST /api/refresh/{platform}` when a refresh is needed, through a small queue (`lib/refresh-queue.ts`).
- Failed backend requests (`lib/api.ts`) are retried once sequentially after active initial requests finish, enforcing a minimum 5s backoff from failure and a 300s retry timeout (`NEXT_PUBLIC_RETRY_TIMEOUT_SECONDS`) without holding pool slots or blocking initial rendering.
- The Unified tab and the analytics are worked out in the browser from the snapshots (`lib/unified-*.ts`).

### Styles and themes

Styles are written in Stylus under `apps/frontend/styles` and compiled to CSS by `npm run styles`. That runs automatically before `npm run dev` and `npm run build`.

The look is controlled by two attributes on the `<html>` element: `data-theme` and `data-mode` (light or dark). A small script in the page head sets them before the first paint, from the browser's storage, so there is no flash of the wrong theme. Theme names and storage keys are listed in `apps/frontend/lib/themes.ts`, and a test fails if that list drifts from the Stylus theme file. See [Themes and dark mode]({{ site.baseurl }}{% link dashboard.md %}#themes-and-dark-mode) for what a user sees.
