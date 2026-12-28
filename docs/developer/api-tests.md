---
title: API tests (Bruno)
parent: Developer guide
nav_order: 3
---

# API tests (Bruno)

The repository has a [Bruno](https://www.usebruno.com/) collection in the `bruno` folder. It holds smoke and contract tests for the backend API: small requests that check each route answers with the status code it should.

1. TOC
{:toc}

## Run the tests

1. Start the backend, for example with `npm run dev:backend` from the repository root.
2. Run the collection from the repository root:

   ```bash
   bru run bruno --env Local
   ```

   This needs Bruno's command-line tool, `bru`. Install it by following the instructions on the Bruno website if you do not have it.

You can also open the `bruno` folder as a collection in the Bruno app and select the `Local` environment.

{: .warning }
The configured-platform refresh test has real side effects. A stale platform is collected and its JSON is written to your **public Gist**. Run it against an account you are happy to publish.

## Environment variables

These live in `bruno/environments/Local.bru`:

| Variable | Meaning |
|----------|---------|
| `baseUrl` | The backend's address. The default is `http://127.0.0.1:8000`. |
| `platform` | A platform that is set up in your `.env`. The refresh test expects `200`. The default is `codeforces`. |
| `unconfiguredPlatform` | A supported platform that is **not** set up in your `.env`. The test expects `409`. The default is `codechef`. |

If you have `CODECHEF_USERNAME` filled in, change `unconfiguredPlatform` to a platform you have left blank, or that test will fail.

## What is tested

| Request | Route | Expected |
|---------|-------|----------|
| `health/health-check.bru` | `GET /api/health` | Always `200` |
| `profile/get-profile.bru` | `GET /api/profile` | `200` with a Gist link and `configured_platforms` (each configured platform mapped to its icon URL string). The test also accepts `404`, but the current route does not return it: if the Gist cannot be reached, the route answers `200` with empty Gist fields, and the Gist assertion then fails. |
| `refresh/refresh-configured.bru` | `POST /api/refresh/{platform}` | `200` with a link to the Gist file; `snapshot` is present only when `updated` is `true`, otherwise `null` |
| `refresh/refresh-unconfigured.bru` | `POST /api/refresh/{platform}` | `409` because the platform is not configured |
| `refresh/refresh-unknown.bru` | `POST /api/refresh/{platform}` | `404` for a name that is not a folder in `app/scrapers` |

## Adding a request

Add a `.bru` file in the folder for its route, or a new folder, and give it assertions on the status code and on the fields it must return. Keep a request that writes to the Gist clearly named and documented, as `refresh-configured` is.

For logic inside the backend, write a normal `pytest` test instead. See [Developer guide]({{ site.baseurl }}{% link developer/index.md %}#run-the-tests).
