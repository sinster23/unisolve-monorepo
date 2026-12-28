// @vitest-environment happy-dom

import { cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readProfileCache } from "@/lib/profile-cache";
import { clearSvgCache, iconUrlFor } from "@/lib/svg-cache";
import { PlatformBadge } from "./PlatformBadge";

const SAMPLE_SVG = '<svg viewBox="0 0 24 24"><path d="M0 0h24v24H0z" fill="#FFA116"/></svg>';

describe("PlatformBadge and SVG cache", () => {
  beforeEach(() => {
    window.localStorage.clear();
    clearSvgCache();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("downloads base SVG once, caches it across mounts, and does not re-fetch on theme/mode changes", async () => {
    const fetchMock = vi.fn(async () => new Response(SAMPLE_SVG, { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const url = "https://cdn.simpleicons.org/leetcode";
    const { container, rerender } = render(
      <>
        <PlatformBadge platform="leetcode" iconUrl={url} />
        <PlatformBadge platform="leetcode" iconUrl={url} />
      </>,
    );

    await waitFor(() => {
      expect(container.querySelectorAll(".recent-row__icon")).toHaveLength(2);
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith(url);

    // Theme / dark-mode switch must not trigger another fetch.
    document.documentElement.setAttribute("data-theme", "matcha-latte");
    document.documentElement.setAttribute("data-mode", "dark");
    rerender(
      <>
        <PlatformBadge platform="leetcode" iconUrl={url} />
        <PlatformBadge platform="leetcode" iconUrl={url} />
      </>,
    );
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Remounting after clearing in-memory state via fresh render still reads localStorage cache.
    cleanup();
    const { container: second } = render(<PlatformBadge platform="leetcode" iconUrl={url} />);
    expect(second.querySelectorAll(".recent-row__icon")).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("falls back to the platform initial letter on fetch or invalid-SVG failure", async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValueOnce(new Response("<html>not found</html>", { status: 404 }));
    vi.stubGlobal("fetch", fetchMock);

    const { container } = render(
      <>
        <PlatformBadge platform="codeforces" iconUrl="https://cdn.simpleicons.org/codeforces" />
        <PlatformBadge platform="atcoder" iconUrl="https://cdn.simpleicons.org/gunicorn" />
      </>,
    );

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const badges = [...container.querySelectorAll(".recent-row__badge")];
    expect(badges.map((b) => b.textContent)).toEqual(["C", "A"]);
    expect(container.querySelectorAll(".recent-row__icon")).toHaveLength(0);

    // Non-OK (404) failure is cached in memory for the session (no extra fetch on remount),
    // but never written to localStorage so a page refresh can retry.
    render(<PlatformBadge platform="atcoder" iconUrl="https://cdn.simpleicons.org/gunicorn" />);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(window.localStorage.getItem("dpa:svg-cache:v1")).toBeNull();
  });

  it("resolves gfg icon links for geeksforgeeks snapshots, falls back for empty icon links, and rejects legacy array profile caches", () => {
    expect(
      iconUrlFor("geeksforgeeks", { gfg: "https://cdn.simpleicons.org/geeksforgeeks" }),
    ).toBe("https://cdn.simpleicons.org/geeksforgeeks");

    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const missingUrl = iconUrlFor("code360", { code360: "" });
    expect(missingUrl).toBeUndefined();
    const { container } = render(<PlatformBadge platform="code360" iconUrl={missingUrl} />);
    expect(container.querySelector(".recent-row__badge")?.textContent).toBe("C");
    expect(container.querySelectorAll(".recent-row__icon")).toHaveLength(0);
    expect(fetchMock).not.toHaveBeenCalled();

    window.localStorage.setItem(
      "dpa:profile:v1",
      JSON.stringify({
        savedAt: Date.now(),
        profile: { gist_id: "g1", gist_url: "https://gist.github.com/g1", configured_platforms: ["gfg"] },
      }),
    );
    expect(readProfileCache()).toBeNull();
  });
});
