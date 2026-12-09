"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { SakugaProgressElement } from "@/types/sakuga";

/** How long the finished bar (ドン!, the check mark) stays on screen before the dashboard opens. */
const FINISH_HOLD_MS = 200;
const FINISH_HOLD_REDUCED_MS = 100;

/** Upper bound on the whole finish, so a stuck animation (e.g. a hidden tab) can never trap the user. */
const FINISH_SAFETY_MS = 8000;

/** If the Sakuga script never registers the element, don't wait for an animation that cannot play. */
const MISSING_SCRIPT_MS = 2500;

/** Display-only floor: the screen stays up at least this long after mount, even if the data
 * arrives instantly. Fetching is NOT delayed — this only gates when `onFinished` may fire.
 * It is also the target for a warm load: the bar is paced to land just before it. */
const MIN_VISIBLE_MS = 3000;

/** The bar's own chase (progress.js, frame()) eases into the last few percent slowly, so after
 * its goal reaches 1 it still needs roughly this long to arrive and fire `sakuga:done`. */
const BAR_SETTLE_MS = 800;

/**
 * Once the data is in hand, the goal is ramped from where the bar is up to 1 so that it reaches
 * 1 at this many ms after mount. Budgeted so the bar's own settle and the finish hold both fit
 * inside MIN_VISIBLE_MS: a warm load then ends at the floor instead of floor + run-out.
 */
const PACE_MS = MIN_VISIBLE_MS - FINISH_HOLD_MS - BAR_SETTLE_MS;

/** How often the paced goal is re-sent to the bar. The bar eases toward it, so this stays smooth. */
const PACE_TICK_MS = 50;

/** The bar never sits below this once Sakuga is up (matches the start of the loading range). */
const BAR_BASELINE = 0.06;

/** While loading, the bar is only sent this far. The last stretch belongs to the finish. */
const LOADING_CEILING = 0.9;

interface LoadingScreenProps {
  /** Real progress of the work, 0..1. */
  fraction: number;

  /**
   * True once all the data is in hand. The bar then runs out to 100% from wherever it is,
   * plays its finish, and only after that is `onFinished` called.
   */
  complete: boolean;

  /** Short status line under the bar. */
  detail?: string;

  /** Called once, after the bar has reached 100% and its finishing effects have played. */
  onFinished: () => void;
}

/**
 * Full-page loading screen built on <sakuga-progress>.
 *
 * The bar is never allowed to jump to the end or disappear when the data arrives early:
 * the fetches only move it up to LOADING_CEILING, a slow creep keeps it alive while a
 * request is slow, and completion always goes through the bar's own 100% animation.
 *
 * Timing: `onFinished` never fires before MIN_VISIBLE_MS after mount. When the data is ready
 * early (a warm load) the bar is paced across that window so it lands at 100% just before the
 * floor, and the screen leaves at about MIN_VISIBLE_MS. When the data is late (a cold load) the
 * bar runs out from wherever it is as soon as the data arrives.
 */
export default function LoadingScreen({ fraction, complete, detail, onFinished }: LoadingScreenProps) {
  const barRef = useRef<SakugaProgressElement>(null);
  const goalRef = useRef(0);
  const finishedRef = useRef(false);
  const onFinishedRef = useRef(onFinished);

  useEffect(() => {
    onFinishedRef.current = onFinished;
  }, [onFinished]);

  // When this instance of the screen appeared. Purely display-side: data fetching never waits
  // on this. The floor (MIN_VISIBLE_MS) is measured from here.
  const [mountedAt] = useState(() => Date.now());

  // Moves the bar's goal forward, never back (Sakuga resets the whole bar if the value drops).
  // If the element has not been upgraded yet, the goal is kept and re-sent once it has been.
  const push = useCallback((goal: number) => {
    goalRef.current = Math.max(goalRef.current, Math.min(1, goal));
    const bar = barRef.current;
    if (bar && typeof bar.set === "function") bar.set(goalRef.current);
  }, []);

  useEffect(() => {
    let cancelled = false;
    void customElements.whenDefined("sakuga-progress").then(() => {
      if (!cancelled) push(0);
    });
    return () => {
      cancelled = true;
    };
  }, [push]);

  // Real progress: map 0..1 of the work onto the part of the bar that loading owns.
  useEffect(() => {
    if (!complete) push(Math.min(LOADING_CEILING, BAR_BASELINE + (LOADING_CEILING - BAR_BASELINE) * fraction));
  }, [fraction, complete, push]);

  // Creep: ease toward the ceiling (never reaching it) so the bar keeps moving even while a
  // single slow platform holds the real progress still.
  useEffect(() => {
    if (complete) return;

    const id = window.setInterval(() => {
      const goal = goalRef.current;
      if (goal < LOADING_CEILING) push(goal + (LOADING_CEILING - goal) * 0.03);
    }, 250);

    return () => window.clearInterval(id);
  }, [complete, push]);

  // Finish: the moment the data is in hand, ramp the bar to 100% so it arrives just before the
  // floor, wait for its own "done", let the finale play, then hand over.
  //
  // The floor gates `onFinished`, not the start of this: if the run-out only began once the floor
  // had elapsed, a warm load (data ready at mount) would idle the bar until MIN_VISIBLE_MS and
  // then add the bar's whole run-out and hold on top — about 5s instead of ~3s.
  useEffect(() => {
    if (!complete) return;

    const bar = barRef.current;
    let cancelled = false;
    const timers: number[] = [];
    let pacer: number | undefined;

    const finish = () => {
      if (finishedRef.current) return;
      finishedRef.current = true;
      onFinishedRef.current();
    };

    // Fires `finish` after `ms`, but never before the display floor has elapsed.
    const finishAfter = (ms: number) => {
      const untilFloor = mountedAt + MIN_VISIBLE_MS - Date.now();
      const id = window.setTimeout(finish, Math.max(ms, untilFloor));
      timers.push(id);
      return id;
    };

    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const onDone = () => {
      finishAfter(reduceMotion ? FINISH_HOLD_REDUCED_MS : FINISH_HOLD_MS);
    };
    bar?.addEventListener("sakuga:done", onDone, { once: true });

    // Only used if Sakuga never shows up. Replaced by the longer safety timer once it does.
    let fallback = finishAfter(MISSING_SCRIPT_MS);

    void customElements.whenDefined("sakuga-progress").then(() => {
      if (cancelled) return;
      window.clearTimeout(fallback);
      fallback = finishAfter(FINISH_SAFETY_MS);

      // Ramp the goal from where the bar is now to 1, arriving PACE_MS after mount. If that
      // moment has already passed (data arrived late, the cold-load case), go straight to 1.
      const startedAt = Date.now();
      const startGoal = Math.max(goalRef.current, BAR_BASELINE);
      const paceEnd = mountedAt + PACE_MS;

      const tick = () => {
        const left = paceEnd - Date.now();
        if (left <= 0) {
          push(1);
          window.clearInterval(pacer);
          return;
        }
        push(startGoal + (1 - startGoal) * (1 - left / (paceEnd - startedAt)));
      };

      tick();
      if (goalRef.current < 1) pacer = window.setInterval(tick, PACE_TICK_MS);
    });

    return () => {
      cancelled = true;
      bar?.removeEventListener("sakuga:done", onDone);
      window.clearInterval(pacer);
      timers.forEach((id) => window.clearTimeout(id));
    };
  }, [complete, mountedAt, push]);

  return (
    <section className="loading-screen" role="status" aria-live="polite">
      <p className="eyebrow">OPEN SOURCE · SELF HOSTED</p>
      <h1 className="loading-screen__title">Gathering your developer profile…</h1>
      <sakuga-progress ref={barRef} label="Loading your dashboard"></sakuga-progress>
      {detail ? <p className="loading-screen__detail">{detail}</p> : null}
    </section>
  );
}
