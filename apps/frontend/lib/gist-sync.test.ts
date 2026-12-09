import { afterEach, describe, expect, it, vi } from "vitest";
import {
  fetchGistSnapshots,
  GistSyncError,
  isStoredSnapshot,
  parseGistId,
} from "./gist-sync";
import type { StoredSnapshot } from "./types";

const GIST_ID = "abc123XYZ";
const GIST_URL = `https://gist.github.com/${GIST_ID}`;
const API_URL = `https://api.github.com/gists/${GIST_ID}`;
const RAW_URL = "https://gist.githubusercontent.com/u/abc/raw/def/github.json";

function snapshot(platform: string, updatedAt = "2024-01-01T00:00:00.000Z"): StoredSnapshot {
  return {
    platform,
    username: "user",
    profile_url: null,
    fetched_at: updatedAt,
    statistics: {
      total_solved: 1,
      easy_solved: null,
      medium_solved: null,
      hard_solved: null,
      total_submissions: null,
      accepted_submissions: null,
      language_stats: {},
      topic_stats: {},
      contest: null,
    },
    solved_problems: [],
    recent_submissions: [],
    activity: null,
    metadata: {
      auth_status: "not_required",
      solved_problems_status: "complete",
      solved_problems_expected: null,
      failed_sections: [],
      warnings: [],
      is_complete: true,
    },
    updated_at: updatedAt,
  };
}

function gistResponse(files: Record<string, unknown>, status = 200): Response {
  return jsonResponse({ files }, status);
}

function jsonResponse(body: unknown, status = 200, headers?: Record<string, string>): Response {
  return new Response(typeof body === "string" ? body : JSON.stringify(body), { status, headers });
}

interface Route {
  match: (url: string) => boolean;
  respond: (url: string) => Response | Promise<Response>;
}

function installFetch(routes: Route[]) {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const mock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ url, init });
    for (const route of routes) {
      if (route.match(url)) return route.respond(url);
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });
  vi.stubGlobal("fetch", mock);
  return { calls, mock };
}

/** Runs `promise` and returns the GistSyncError it rejected with. */
async function rejectedWith(promise: Promise<unknown>): Promise<GistSyncError> {
  try {
    await promise;
  } catch (error) {
    expect(error).toBeInstanceOf(GistSyncError);
    return error as GistSyncError;
  }
  throw new Error("Expected fetchGistSnapshots to reject");
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("parseGistId", () => {
  it.each<[string, string | null]>([
    ["https://gist.github.com/abc123", "abc123"],
    ["https://gist.github.com/octocat/abc123", "abc123"],
    ["https://gist.github.com/abc123/", "abc123"],
    ["  https://gist.github.com/abc-123_X  ", "abc-123_X"],
    ["http://gist.github.com/abc123", null],
    ["https://example.com/abc123", null],
    ["https://gist.github.com/", null],
    ["https://gist.github.com/a/b/c", null],
    ["https://gist.github.com/bad$id", null],
    ["not a url", null],
    ["", null],
  ])("parseGistId(%j) === %j", (input, expected) => {
    expect(parseGistId(input)).toBe(expected);
  });
});

describe("isStoredSnapshot", () => {
  it("accepts a well-formed snapshot", () => {
    expect(isStoredSnapshot(snapshot("leetcode"))).toBe(true);
  });

  it.each<[string, unknown]>([
    ["null", null],
    ["array", []],
    ["missing platform", { ...snapshot("x"), platform: undefined }],
    ["empty platform", { ...snapshot("x"), platform: "" }],
    ["unparseable updated_at", { ...snapshot("x"), updated_at: "nope" }],
    ["missing updated_at", { ...snapshot("x"), updated_at: undefined }],
    ["statistics not an object", { ...snapshot("x"), statistics: 1 }],
    ["missing solved_problems", { ...snapshot("x"), solved_problems: undefined }],
    ["solved_problems not an array", { ...snapshot("x"), solved_problems: {} }],
    ["missing recent_submissions", { ...snapshot("x"), recent_submissions: undefined }],
    ["recent_submissions not an array", { ...snapshot("x"), recent_submissions: "nope" }],
    ["missing metadata", { ...snapshot("x"), metadata: undefined }],
    ["metadata null", { ...snapshot("x"), metadata: null }],
    ["metadata array", { ...snapshot("x"), metadata: [] }],
    [
      "metadata.failed_sections not an array",
      { ...snapshot("x"), metadata: { ...snapshot("x").metadata, failed_sections: "bad" } },
    ],
    [
      "metadata.warnings not an array",
      { ...snapshot("x"), metadata: { ...snapshot("x").metadata, warnings: null } },
    ],
  ])("rejects %s", (_label, value) => {
    expect(isStoredSnapshot(value)).toBe(false);
  });
});

describe("fetchGistSnapshots", () => {
  it("parses a valid gist and fetches a truncated file from its raw_url", async () => {
    const leetcode = snapshot("leetcode", "2024-01-01T00:00:00.000Z");
    const github = snapshot("github", "2024-01-02T00:00:00.000Z");
    const { calls } = installFetch([
      {
        match: (url) => url === API_URL,
        respond: () =>
          gistResponse({
            "leetcode.json": { content: JSON.stringify(leetcode) },
            "github.json": { truncated: true, raw_url: RAW_URL },
          }),
      },
      { match: (url) => url === RAW_URL, respond: () => jsonResponse(github) },
    ]);

    const result = await fetchGistSnapshots(GIST_URL);

    expect(result).toEqual({ leetcode, github });
    expect(calls).toHaveLength(2);
    expect(calls[0].url).toBe(API_URL);
    expect(calls[1].url).toBe(RAW_URL);
    expect((calls[0].init?.headers as Record<string, string>)?.Accept).toBe(
      "application/vnd.github+json",
    );
    expect(calls[0].init?.signal).toBeInstanceOf(AbortSignal);
  });

  it("reads inline content when it is present, and raw_url when content is missing", async () => {
    const inline = snapshot("inline");
    const fetched = snapshot("fetched", "2024-03-03T00:00:00.000Z");
    installFetch([
      {
        match: (url) => url === API_URL,
        respond: () =>
          gistResponse({
            "inline.json": { content: JSON.stringify(inline), truncated: false },
            "fetched.json": { raw_url: RAW_URL },
          }),
      },
      { match: (url) => url === RAW_URL, respond: () => jsonResponse(fetched) },
    ]);

    await expect(fetchGistSnapshots(GIST_URL)).resolves.toEqual({ inline, fetched });
  });

  it("classifies a gist 404 as not_found", async () => {
    installFetch([{ match: (url) => url === API_URL, respond: () => jsonResponse({}, 404) }]);

    const error = await rejectedWith(fetchGistSnapshots(GIST_URL));

    expect(error.kind).toBe("not_found");
    expect(error.status).toBe(404);
  });

  it.each<[number, Record<string, string> | undefined, string]>([
    [429, undefined, "rate_limited"],
    [403, undefined, "forbidden"],
    [403, { "x-ratelimit-remaining": "0" }, "rate_limited"],
    [403, { "retry-after": "30" }, "rate_limited"],
    [401, undefined, "forbidden"],
  ])("HTTP %i (headers %j) -> %s", async (status, headers, kind) => {
    installFetch([
      { match: (url) => url === API_URL, respond: () => jsonResponse({}, status, headers) },
    ]);

    const error = await rejectedWith(fetchGistSnapshots(GIST_URL));

    expect(error.kind).toBe(kind);
    expect(error.status).toBe(status);
  });

  it("classifies a 403 whose body mentions the rate limit as rate_limited", async () => {
    installFetch([
      {
        match: (url) => url === API_URL,
        respond: () => jsonResponse({ message: "API rate limit exceeded" }, 403),
      },
    ]);

    const error = await rejectedWith(fetchGistSnapshots(GIST_URL));

    expect(error.kind).toBe("rate_limited");
  });

  it.each([500, 502, 503])("classifies HTTP %i as server", async (status) => {
    installFetch([
      { match: (url) => url === API_URL, respond: () => jsonResponse({}, status) },
    ]);

    const error = await rejectedWith(fetchGistSnapshots(GIST_URL));

    expect(error.kind).toBe("server");
    expect(error.status).toBe(status);
  });

  it("classifies a fetch rejection as network", async () => {
    installFetch([
      {
        match: (url) => url === API_URL,
        respond: () => {
          throw new Error("offline");
        },
      },
    ]);

    const error = await rejectedWith(fetchGistSnapshots(GIST_URL));

    expect(error.kind).toBe("network");
    expect(error.status).toBeNull();
  });

  it("skips a failing raw_url fetch (network or HTTP error) without discarding other platforms", async () => {
    const leetcode = snapshot("leetcode", "2024-01-01T00:00:00.000Z");
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    installFetch([
      {
        match: (url) => url === API_URL,
        respond: () =>
          gistResponse({
            "leetcode.json": { content: JSON.stringify(leetcode) },
            "github.json": { truncated: true, raw_url: RAW_URL },
            "codeforces.json": {
              truncated: true,
              raw_url: "https://gist.githubusercontent.com/u/abc/raw/def/codeforces.json",
            },
          }),
      },
      {
        match: (url) => url === RAW_URL,
        respond: () => {
          throw new Error("offline");
        },
      },
      {
        match: (url) => url.endsWith("/codeforces.json"),
        respond: () => jsonResponse({}, 404),
      },
    ]);

    const result = await fetchGistSnapshots(GIST_URL);

    expect(result).toEqual({ leetcode });
    expect(warnSpy).toHaveBeenCalledTimes(2);
    warnSpy.mockRestore();
  });

  it("classifies a body-read failure as network", async () => {
    installFetch([
      {
        match: (url) => url === API_URL,
        respond: () =>
          ({
            ok: true,
            status: 200,
            headers: new Headers(),
            text: () => Promise.reject(new Error("read failed")),
          }) as unknown as Response,
      },
    ]);

    const error = await rejectedWith(fetchGistSnapshots(GIST_URL));

    expect(error.kind).toBe("network");
  });

  it("classifies an unparseable JSON body as malformed", async () => {
    installFetch([
      { match: (url) => url === API_URL, respond: () => jsonResponse("not json{{", 200) },
    ]);

    const error = await rejectedWith(fetchGistSnapshots(GIST_URL));

    expect(error.kind).toBe("malformed");
  });

  it.each<[string, unknown]>([
    ["an array payload", [1, 2, 3]],
    ["files that is not an object", { files: "nope" }],
    ["a payload without files", {}],
  ])("classifies %s as malformed", async (_label, payload) => {
    installFetch([{ match: (url) => url === API_URL, respond: () => jsonResponse(payload) }]);

    const error = await rejectedWith(fetchGistSnapshots(GIST_URL));

    expect(error.kind).toBe("malformed");
  });

  it("rejects an invalid gist URL as malformed without hitting the network", async () => {
    const { mock } = installFetch([]);

    const error = await rejectedWith(fetchGistSnapshots("https://example.com/not-a-gist"));

    expect(error.kind).toBe("malformed");
    expect(mock).not.toHaveBeenCalled();
  });

  it("ignores manifest.json, invalid keys, non-json files and corrupted snapshots", async () => {
    const good = snapshot("good");
    const { calls } = installFetch([
      {
        match: (url) => url === API_URL,
        respond: () =>
          gistResponse({
            "manifest.json": { content: JSON.stringify(snapshot("manifest")) },
            "README.md": { content: "# hi" },
            "UPPER.json": { content: JSON.stringify(snapshot("UPPER")) },
            "has space.json": { content: JSON.stringify(snapshot("has space")) },
            "toolongplatformname_12345678901234.json": {
              content: JSON.stringify(snapshot("toolongplatformname_12345678901234")),
            },
            "notobject.json": "not-an-object",
            "broken.json": { content: "not-json{{" },
            "wrongshape.json": { content: JSON.stringify({ platform: "wrongshape" }) },
            "nofetch.json": { content: 123 },
            "good.json": { content: JSON.stringify(good) },
          }),
      },
    ]);

    const result = await fetchGistSnapshots(GIST_URL);

    expect(Object.keys(result)).toEqual(["good"]);
    expect(calls).toHaveLength(1);
  });

  it("skips a 404 on a truncated file raw_url rather than rejecting as not_found", async () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    installFetch([
      {
        match: (url) => url === API_URL,
        respond: () => gistResponse({ "github.json": { truncated: true, raw_url: RAW_URL } }),
      },
      { match: (url) => url === RAW_URL, respond: () => jsonResponse({}, 404) },
    ]);

    await expect(fetchGistSnapshots(GIST_URL)).resolves.toEqual({});
    expect(warnSpy).toHaveBeenCalledTimes(1);
    warnSpy.mockRestore();
  });

  it("skips a truncated file whose raw_url is missing or not https", async () => {
    const leetcode = snapshot("leetcode");
    const { calls } = installFetch([
      {
        match: (url) => url === API_URL,
        respond: () =>
          gistResponse({
            "a.json": { truncated: true },
            "b.json": { truncated: true, raw_url: "ftp://example.com/b.json" },
            "c.json": { truncated: true, raw_url: "not a url" },
            "d.json": { truncated: true, raw_url: "http://example.com/d.json" },
            "leetcode.json": { content: JSON.stringify(leetcode) },
          }),
      },
    ]);

    await expect(fetchGistSnapshots(GIST_URL)).resolves.toEqual({ leetcode });
    expect(calls).toHaveLength(1);
  });
});
