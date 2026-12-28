"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { SakugaTabsElement, SakugaToastElement } from "@/types/sakuga";
import LoadingScreen from "@/components/LoadingScreen";
import OverviewPanel from "@/components/OverviewPanel";
import PlatformPanel from "@/components/PlatformPanel";
import ProfileHeader from "@/components/ProfileHeader";
import SubmissionsPage from "@/components/SubmissionsPage";
import { useSakugaEvent } from "@/components/useSakugaEvent";
import type { PlatformData } from "@/lib/types";
import { UNIFIED_TAB } from "@/lib/unified-stats";
import { useDashboardData } from "@/lib/use-dashboard-data";
import { useHorizontalScroll } from "@/lib/use-horizontal-scroll";

const SUBMISSIONS_HASH = "#submissions";

export default function Home() {
  const {
    phase,
    profile,
    profileError,
    owner,
    platforms,
    platformIcons,
    states,
    loadErrors,
    progress,
    refresh,
    reload,
    finishLoading,
  } = useDashboardData();

  // The tab title carries the owner's name once it has loaded. The static export only
  // knows the generic title set in layout.tsx.
  const ownerName = owner?.name ?? owner?.username;
  useEffect(() => {
    if (!ownerName) return;
    const title = `${ownerName} | Dev Profile`;
    // Next.js also manages <title>, so put the name back if the generic one returns.
    const apply = () => {
      if (document.title !== title) document.title = title;
    };
    apply();
    const observer = new MutationObserver(apply);
    observer.observe(document.head, { subtree: true, childList: true, characterData: true });
    return () => observer.disconnect();
  }, [ownerName]);

  // The tab the user picked. The effective tab is derived, so it can never point at a
  // platform that is not configured. The unified tab comes first and opens by default.
  const [selected, setSelected] = useState<string | null>(null);
  const active =
    selected === UNIFIED_TAB || (selected && platforms.includes(selected))
      ? selected
      : UNIFIED_TAB;

  // The tabs only exist once the dashboard is showing (and are remounted if the platform
  // list changes). Holding the element in state, via a callback ref, makes useSakugaEvent
  // attach its listener when the element actually appears.
  const [tabsEl, setTabsEl] = useState<SakugaTabsElement | null>(null);
  const toastRef = useRef<SakugaToastElement>(null);

  const { edges: tabScrollEdges, scrollByDirection: scrollPlatformTabs } = useHorizontalScroll(
    tabsEl,
    {
      customElementTag: "sakuga-tabs",
      shadowSelector: ".tabs",
      dependencyKey: platforms.join(","),
    },
  );

  // The Submissions page is a view inside this page (not a route), so it reuses the data
  // already loaded. The #submissions hash keeps the browser's back button working.
  const [view, setView] = useState<"dashboard" | "submissions">("dashboard");
  useEffect(() => {
    const sync = () =>
      setView(window.location.hash === SUBMISSIONS_HASH ? "submissions" : "dashboard");
    sync();
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);

  const openSubmissions = useCallback(() => {
    window.location.hash = SUBMISSIONS_HASH;
    window.scrollTo(0, 0);
  }, []);

  const closeSubmissions = useCallback(() => {
    // pushState does not fire hashchange, so switch the view directly.
    window.history.pushState(null, "", window.location.pathname + window.location.search);
    setView("dashboard");
    window.scrollTo(0, 0);
  }, []);

  const loadedSnapshots = useMemo(
    () =>
      platforms
        .map((platform) => states[platform]?.snapshot ?? null)
        .filter((snapshot): snapshot is NonNullable<typeof snapshot> => snapshot !== null) as PlatformData[],
    [platforms, states],
  );

  const notify = useCallback((message: string) => {
    // `show` only exists once the Sakuga script has upgraded the element.
    toastRef.current?.show?.(message);
  }, []);

  const onTabChange = useCallback((event: CustomEvent<{ value: string }>) => {
    setSelected(event.detail.value);
  }, []);
  useSakugaEvent(tabsEl, "change", onTabChange);

  useEffect(() => {
    if (profileError) notify(profileError.message);
  }, [profileError, notify]);

  useEffect(() => {
    if (phase === "ready" && loadErrors.length > 0) {
      notify(`Could not load: ${loadErrors.join(", ")}`);
    }
  }, [phase, loadErrors, notify]);

  const loading = phase === "loading" || phase === "finishing";
  const detail =
    phase === "finishing"
      ? "All set."
      : progress.total === 0
        ? "Connecting to your backend…"
        : `${progress.done} of ${progress.total} platforms ready`;

  return (
    <main className="wrap dashboard-page">
      {loading ? (
        <LoadingScreen
          fraction={progress.fraction}
          complete={phase === "finishing"}
          detail={detail}
          onFinished={finishLoading}
        />
      ) : (
        <>
          {owner ? <ProfileHeader owner={owner} platformCount={platforms.length} /> : null}

          {profileError ? (
            <section className="profile-error" role="alert">
              <h2>Could not load your profile</h2>
              <p>{profileError.message}</p>
              <sakuga-button onClick={() => void reload()}>Try again</sakuga-button>
            </section>
          ) : platforms.length === 0 ? (
            <section className="profile-empty">
              <h2>No platforms configured</h2>
              <p>Add at least one platform username or credential in the backend configuration.</p>
            </section>
          ) : view === "submissions" ? (
            <SubmissionsPage
              snapshots={loadedSnapshots}
              platformIcons={platformIcons}
              onBack={closeSubmissions}
            />
          ) : (
            <>
              <nav className="platform-tabs" aria-label="Developer platforms">
                <div
                  className={`platform-tabs__scroller${
                    tabScrollEdges.scrollable ? " platform-tabs__scroller--scrollable" : ""
                  }${tabScrollEdges.left ? " platform-tabs__scroller--left" : ""}${
                    tabScrollEdges.right ? " platform-tabs__scroller--right" : ""
                  }`}
                >
                  <sakuga-tabs
                    ref={(el) => setTabsEl(el as SakugaTabsElement | null)}
                    key={platforms.join(",")}
                    label="Platforms"
                  >
                    <option value={UNIFIED_TAB}>Unified</option>
                    {platforms.map((platform) => (
                      <option key={platform} value={platform}>
                        {platform}
                      </option>
                    ))}
                  </sakuga-tabs>

                  {tabScrollEdges.left ? (
                    <button
                      type="button"
                      className="platform-tabs__scroll-btn platform-tabs__scroll-btn--prev"
                      aria-label="Scroll platforms left"
                      onClick={() => scrollPlatformTabs(-1)}
                    >
                      <svg viewBox="0 0 12 12" aria-hidden="true">
                        <path d="M7.5 2.5 4 6l3.5 3.5" />
                      </svg>
                    </button>
                  ) : null}

                  {tabScrollEdges.right ? (
                    <button
                      type="button"
                      className="platform-tabs__scroll-btn platform-tabs__scroll-btn--next"
                      aria-label="Scroll platforms right"
                      onClick={() => scrollPlatformTabs(1)}
                    >
                      <svg viewBox="0 0 12 12" aria-hidden="true">
                        <path d="M4.5 2.5 8 6l-3.5 3.5" />
                      </svg>
                    </button>
                  ) : null}
                </div>

                {profile?.gist_url ? (
                  <a
                    className="sk-link platform-tabs__gist"
                    href={profile.gist_url}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    Open profile Gist ↗
                  </a>
                ) : null}
              </nav>

              {active === UNIFIED_TAB ? (
                <OverviewPanel
                  platforms={platforms}
                  platformIcons={platformIcons}
                  states={states}
                  onRefreshAll={() => {
                    void Promise.all(platforms.map((platform) => refresh(platform)));
                  }}
                  onOpenSubmissions={openSubmissions}
                />
              ) : (
                <PlatformPanel
                  platform={active}
                  state={active ? states[active] : undefined}
                  onRefresh={() => {
                    if (active) void refresh(active);
                  }}
                />
              )}
            </>
          )}
        </>
      )}

      <div className="toast-slot">
        <sakuga-toast ref={toastRef}></sakuga-toast>
      </div>
    </main>
  );
}
