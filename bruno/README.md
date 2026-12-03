# API tests (Bruno)

Smoke and contract tests for the FastAPI backend, run with [Bruno](https://www.usebruno.com/).

## Run

Start the backend first, then from the repository root:

```bash
bru run bruno --env Local
```

Or open the `bruno` folder as a collection in the Bruno app and select the `Local` environment.

## Environment variables (`environments/Local.bru`)

| Variable | Meaning |
|---|---|
| `baseUrl` | Backend base URL (default `http://127.0.0.1:8000`) |
| `platform` | A platform configured in `.env`; the refresh request asserts `200` (default `codeforces`) |
| `unconfiguredPlatform` | A supported platform with no username/credentials in `.env`; asserts `409` (default `codechef`) |

## Requests

- `health/health-check.bru` — `GET /api/health`, always `200`
- `profile/get-profile.bru` — `GET /api/profile`, `200` with a Gist URL or `404` before the first snapshot
- `refresh/refresh-configured.bru` — `POST /api/refresh/{platform}`, returns the JSON snapshot and Gist file link
- `refresh/refresh-unconfigured.bru` — `POST /api/refresh/{platform}`, `409` when the platform is not configured
- `refresh/refresh-unknown.bru` — `POST /api/refresh/{platform}`, `404` for a folder that is not in `app/scrapers`

`refresh/refresh-configured.bru` has real side effects: a stale platform is scraped and its JSON is written to the public Gist.
