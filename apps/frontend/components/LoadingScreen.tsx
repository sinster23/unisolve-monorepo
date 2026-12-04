"use client";

import { useCallback, useEffect, useRef } from "react";
import type { SakugaProgressElement } from "@/types/sakuga";

/** How long the finished bar (ドン!, the check mark) stays on screen before the dashboard opens. */
const FINISH_HOLD_MS = 1400;
const FINISH_HOLD_REDUCED_MS = 250;

/** Upper bound on the whole finish, so a stuck animation (e.g. a hidden tab) can never trap the user. */
const FINISH_SAFETY_MS = 8000;

/** If the Sakuga script never registers the element, don't wait for an animation that cannot play. */
const MISSING_SCRIPT_MS = 2500;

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
 */
export default function LoadingScreen({ fraction, complete, detail, onFinished }: LoadingScreenProps) {
  const barRef = useRef<SakugaProgressElement>(null);
  const goalRef = useRef(0);
  const finishedRef = useRef(false);
  const onFinishedRef = useRef(onFinished);

  useEffect(() => {
    onFinishedRef.current = onFinished;
  }, [onFinished]);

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
    if (!complete) push(Math.min(LOADING_CEILING, 0.06 + (LOADING_CEILING - 0.06) * fraction));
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

  // Finish: run the bar out to 100%, wait for its own "done", let the finale play, then hand over.
  useEffect(() => {
    if (!complete) return;

    const bar = barRef.current;
    let cancelled = false;
    const timers: number[] = [];

    const finish = () => {
      if (finishedRef.current) return;
      finishedRef.current = true;
      onFinishedRef.current();
    };

    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const onDone = () => {
      timers.push(window.setTimeout(finish, reduceMotion ? FINISH_HOLD_REDUCED_MS : FINISH_HOLD_MS));
    };
    bar?.addEventListener("sakuga:done", onDone, { once: true });

    // Only used if Sakuga never shows up. Replaced by the longer safety timer once it does.
    let fallback = window.setTimeout(finish, MISSING_SCRIPT_MS);
    timers.push(fallback);

    void customElements.whenDefined("sakuga-progress").then(() => {
      if (cancelled) return;
      window.clearTimeout(fallback);
      fallback = window.setTimeout(finish, FINISH_SAFETY_MS);
      timers.push(fallback);
      push(1);
    });

    return () => {
      cancelled = true;
      bar?.removeEventListener("sakuga:done", onDone);
      timers.forEach((id) => window.clearTimeout(id));
    };
  }, [complete, push]);

  return (
    <section className="loading-screen" role="status" aria-live="polite">
      <p className="eyebrow">OPEN SOURCE · SELF HOSTED</p>
      <h1 className="loading-screen__title">Gathering your developer profile…</h1>
      <sakuga-progress ref={barRef} label="Loading your dashboard"></sakuga-progress>
      {detail ? <p className="loading-screen__detail">{detail}</p> : null}
    </section>
  );
}
