---
title: Adding a platform
parent: Developer guide
nav_order: 2
---

# Adding a platform

A platform is supported by an **adapter**: a small package that collects one person's data from one site and returns it in UniSolve's shared format. This page walks through writing one.

1. TOC
{:toc}

## Before you start

- Prefer the platform's documented API. If it has none, be careful with scraping and respect its terms and request limits.
- An adapter must not depend on FastAPI routes or on the frontend. It only knows about settings and the shared models.
- Read an existing adapter first. `app/scrapers/codeforces` is a complete example of the public-API case with incremental updates. The others show logins, cookies and tokens.

## How an adapter is found

You do not register an adapter by hand. `services/registry.py` looks at every package under `app/scrapers` when the backend builds its refresh service. A package is registered when all of these hold:

- Its folder name is the **platform key**, for example `codeforces`. The same key is the API path (`/api/refresh/codeforces`) and the Gist file name (`codeforces.json`).
- The package's `__init__.py` exports a class whose name ends in `Scraper`.
- Its `exceptions.py` defines at least one exception that inherits **directly** from `Exception`. This is the adapter's base error.

If a package has no `Scraper` class it is skipped quietly. If a package has a `Scraper` class but no base error, building the registry raises an `ImportError`.

## Steps

### 1. Create the package

Use the same file layout as the existing adapters:

| File | What goes in it |
|------|-----------------|
| `__init__.py` | Exports the scraper class |
| `exceptions.py` | The base error and its subclasses |
| `client.py` | HTTP calls, throttling and retries |
| `queries.py` | URLs, GraphQL documents and request parameters |
| `models.py` | Pydantic models for the platform's raw responses |
| `normalizer.py` | Turns raw responses into the shared models |
| `scraper.py` | The scraper class that ties these together |

### 2. Define the errors

```python
class ExampleError(Exception):
    """Base class for all Example adapter errors."""


class UserNotFoundError(ExampleError):
    """No Example user with the requested name."""
```

The base class is how the refresh service tells an expected failure from a bug. An error that inherits from your base is recorded as a failed refresh, and the old data stays in place. Any other exception is treated as a bug and propagates.

Keep error messages meaningful for the person running UniSolve, because they appear in the logs and in [Troubleshooting]({{ site.baseurl }}{% link troubleshooting.md %}). Never include a password, token or cookie in one.

### 3. Write the scraper class

The class must:

- be an async context manager (`__aenter__` and `__aexit__`), closing its HTTP client on exit
- accept a `settings` keyword argument in its constructor
- have `platform` and `storage_key` attributes
- have `async def fetch_all(self, username=None) -> PlatformData`

```python
class ExampleScraper:
    platform = "example"
    storage_key = "example"  # the Gist file key, same as the folder name

    def __init__(self, client=None, settings=None):
        self._settings = settings or get_settings()
        self._owns_client = client is None
        self._client = client or ExampleClient(self._settings)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        if self._owns_client:
            await self._client.close()

    async def fetch_all(self, username=None) -> PlatformData:
        username = username or self._settings.example_username
        ...
```

The refresh service calls `fetch_all()` with no argument, so the username comes from your settings. Accepting a `client` argument lets tests pass in a fake.

{: .note }
The key and `PlatformData.platform` can differ. GeeksforGeeks uses the key `gfg`, while its data says `geeksforgeeks`. The key decides the file name and the API path.

### 4. Return honest data

`fetch_all` returns a `PlatformData` (see `app/models/common.py`). The important rules:

- **`None` means "not provided".** Do not put `0` where the platform gave you nothing. The dashboard leaves out a tile it has no value for.
- **Describe how complete the data is** in `metadata`: set `solved_problems_status` to `complete`, `partial` or `unavailable`, list any section that failed in `failed_sections`, and add a readable line to `warnings` for each problem.
- **Partial data is not saved by default.** Unless `ALLOW_PARTIAL_SNAPSHOTS` is on, only a complete result replaces the stored snapshot, so do not label data `complete` unless every page was retrieved.
- **Set `auth_status`** to `not_required`, `authenticated` and so on, so the dashboard and the logs can tell what happened.
- **Dates must be timezone-aware**, and days are counted in UTC.

### 5. Think about incremental updates

A full history can take many requests. If the platform allows it, read the previous snapshot through the storage layer (`GistStore.load`) and fetch only what is newer. The Codeforces adapter does this: it stops once it reaches the newest stored submission and merges the new rows in.

The rule to keep: if an incremental run cannot finish, **raise** instead of returning a half-updated result. The refresh service then records the failure and leaves the stored data alone, so the next run tries the same window again.

### 6. Add the settings

In `app/config.py`:

- Add a `<key>_username` field if the platform needs a username, and use `SecretStr` for any password, token or cookie.
- If the platform needs credentials, add a `has_<key>_credentials` property that says whether they are present.

`is_platform_configured()` uses these names to decide whether a platform is on: a non-blank `<key>_username`, or a true `has_<key>_credentials`. Because the platform shows on the dashboard only when it is configured, the names must follow this pattern.

Then add the setting, left blank, to `.env.example`. A blank value means the platform is off.

### 7. Write tests

Add `apps/backend/tests/<key>/test_<key>_fetch_all.py`. Tests are plain `pytest` with `asyncio_mode = auto`, so an `async def test_...` just works. Pass a fake client so no test touches the network, and cover at least:

- a normal run
- a user that does not exist
- a failure partway through, and the `metadata` that results
- an incremental run, if you wrote one

An optional `live_check.py` next to the tests is a handy script for trying the adapter against the real platform by hand. Name it so `pytest` does not collect it (the collected pattern is `test_*.py`).

### 8. Add the icon and document it

- Add `<key>` and its full SVG URL to `PLATFORM_ICONS` in `apps/backend/app/platform_icons.py`. If omitted, `GET /api/profile` returns `""` for the icon and the dashboard falls back to the platform's initial letter.
- Add a page under `docs/configuration/` for the platform, following the others, and add it to the table in `docs/configuration/index.md`.
- Add it to the platform list in `README.md`.
- Add any new error message to [Troubleshooting]({{ site.baseurl }}{% link troubleshooting.md %}), using the exact text from the code.

## Frontend

You should not need to change the frontend. It builds the platform tabs from the list the backend returns and reads whatever snapshot files it finds in the Gist. If your adapter fills in the shared models, the tiles, the calendar and the Unified tab pick it up.

## Check it works

1. Run `python -m pytest` from `apps/backend`.
2. Fill in the new setting in `.env`, start the backend, and call `POST /api/refresh/<key>`. You can use the `refresh` requests in the [Bruno collection]({{ site.baseurl }}{% link developer/api-tests.md %}).
3. Open the Gist and check that `<key>.json` and `manifest.json` look right.

{: .warning }
A refresh writes to your real, public Gist. Use a test account, or check the output first, before you collect from an account you care about.
