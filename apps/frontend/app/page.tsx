"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { SakugaTabsElement, SakugaToastElement } from "@/types/sakuga";
import LoadingScreen from "@/components/LoadingScreen";
import OverviewPanel from "@/components/OverviewPanel";
import PlatformPanel from "@/components/PlatformPanel";
import { useSakugaEvent } from "@/components/useSakugaEvent";
import { UNIFIED_TAB } from "@/lib/unified-stats";
import { useDashboardData } from "@/lib/use-dashboard-data";

export default function Home() {
  const {
    phase,
    profile,
    profileError,
    platforms,
    states,
    loadErrors,
    progress,
    refresh,
    reload,
    finishLoading,
  } = useDashboardData();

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
          <section className="hero">
            <p className="eyebrow">OPEN SOURCE · SELF HOSTED</p>
            <h1>Your developer profile, in one place.</h1>
            <p className="lede">
              One current view of your coding activity, contest performance and solved problems.
            </p>
          </section>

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
          ) : (
            <>
              <nav className="platform-tabs" aria-label="Developer platforms">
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
                  states={states}
                  onRefreshAll={() => {
                    void Promise.all(platforms.map((platform) => refresh(platform)));
                  }}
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
