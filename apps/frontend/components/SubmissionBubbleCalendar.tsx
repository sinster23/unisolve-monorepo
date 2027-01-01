"use client";

import { interpolateRgbBasis } from "d3-interpolate";
import { scaleSqrt } from "d3-scale";
import { arc, pie, type PieArcDatum } from "d3-shape";
import { utcSunday } from "d3-time";
import { useMemo, useState, type ReactNode } from "react";
import { buildDayMatrix, type DayCell } from "@/lib/day-matrix";
import type { FirstAcceptedView } from "@/lib/first-accepted";
import type { PlatformData } from "@/lib/types";
import { useHorizontalScroll } from "@/lib/use-horizontal-scroll";
import { ThemedSelect } from "./ThemedSelect";
import styles from "./SubmissionBubbleCalendar.module.css";

const DAY_MS = 86_400_000;
const PITCH = 16;
const MONTH_GAP = 14;
const LEFT = 30;
const TOP = 22;
const MIN_RADIUS = 2.4;
const MAX_RADIUS = 7.2;

// Same hues as the difficulty chart: hard (pink) -> medium (amber) -> easy (mint).
const COLOR_OK = "#2bb8a3";
const COLOR_WARN = "#f2a93b";
const COLOR_FAIL = "#ff5fa8";
const passRamp = interpolateRgbBasis([COLOR_FAIL, COLOR_WARN, COLOR_OK]);

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAY_LABELS: Array<[row: number, label: string]> = [
  [1, "Mon"],
  [3, "Wed"],
  [5, "Fri"],
];

const sliceGenerator = pie<number>().sort(null);
const dateFormatter = new Intl.DateTimeFormat("en", { dateStyle: "medium", timeZone: "UTC" });

type Mode = "donut" | "tint";

/** Which days the calendar draws: every submission, or only each problem's first accepted one. */
type Filter = "all" | "first";

const FILTER_OPTIONS: Array<{ value: Filter; label: string }> = [
  { value: "all", label: "All submissions" },
  { value: "first", label: "First accepted only" },
];

interface PlacedDay {
  date: string;
  x: number;
  y: number;
  cell: DayCell | undefined;
}

function isoDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function describeDay(date: string, cell: DayCell | undefined, firstOnly: boolean): string {
  const label = dateFormatter.format(new Date(`${date}T00:00:00Z`));
  if (firstOnly) {
    return cell
      ? `${label} · ${plural(cell.total, "problem")} solved for the first time`
      : `${label} · no first solves`;
  }
  if (!cell) return `${label} · no submissions`;
  if (!cell.splitKnown || cell.accepted === null || cell.failed === null) {
    return `${label} · ${plural(cell.total, "submission")} · pass/fail split unavailable`;
  }
  const rate = Math.round((cell.accepted / cell.total) * 100);
  return `${label} · ${plural(cell.total, "submission")} · ${cell.accepted} accepted, ${cell.failed} failed (${rate}% pass)`;
}

interface DayMarkProps {
  cell: DayCell;
  radius: number;
  mode: Mode;
}

function DayMark({ cell, radius, mode }: DayMarkProps) {
  let body: ReactNode;

  if (cell.splitKnown && cell.accepted !== null && cell.failed !== null) {
    if (mode === "donut") {
      const generator = arc<PieArcDatum<number>>().innerRadius(radius * 0.5).outerRadius(radius);
      const slices = sliceGenerator([cell.accepted, cell.failed]);
      body = slices.map((slice, index) =>
        slice.value > 0 ? (
          <path key={index} d={generator(slice) ?? undefined} fill={index === 0 ? COLOR_OK : COLOR_FAIL} />
        ) : null,
      );
    } else {
      body = <circle r={radius} fill={passRamp(cell.accepted / cell.total)} />;
    }
  } else {
    body = <circle r={radius} fill="var(--sk-track)" />;
  }

  return (
    <>
      {cell.isStreakHead ? (
        <circle r={radius} className={`${styles.ripple} ${styles.rippleStreak}`} />
      ) : null}
      {cell.isPeak ? <circle r={radius} className={`${styles.ripple} ${styles.ripplePeak}`} /> : null}
      {body}
    </>
  );
}

export interface SubmissionBubbleCalendarProps {
  snapshot: PlatformData;

  /** Heading text. Defaults to "Submission Rhythm". */
  title?: string;

  /**
   * Each problem's first accepted submission, when known. When given, a dropdown lets the
   * viewer switch from "All submissions" to "First accepted only". Without it (or when no
   * problem has a first-solve time) the dropdown is not shown.
   */
  firstAccepted?: FirstAcceptedView | null;
}

/**
 * Calendar of submission activity. Each active day is a bubble sized by submission volume;
 * days with a known pass/fail split are drawn as an accepted/failed donut (or tinted by pass
 * rate). Days without verdict data stay neutral instead of guessing.
 */
export function SubmissionBubbleCalendar({
  snapshot,
  title = "Submission Rhythm",
  firstAccepted = null,
}: SubmissionBubbleCalendarProps) {
  const [filter, setFilter] = useState<Filter>("all");
  const firstOnly = filter === "first" && firstAccepted !== null;
  const matrix = useMemo(
    () => buildDayMatrix(firstOnly && firstAccepted ? firstAccepted.snapshot : snapshot),
    [snapshot, firstAccepted, firstOnly],
  );
  const [pickedYear, setPickedYear] = useState<number | null>(null);
  const [pickedMode, setMode] = useState<Mode>("donut");
  const [activeDate, setActiveDate] = useState<string | null>(null);
  const [yearTrackEl, setYearTrackEl] = useState<HTMLDivElement | null>(null);

  const yearsDescending = useMemo(() => [...matrix.years].reverse(), [matrix.years]);
  const yearOptions = useMemo(
    () => yearsDescending.map((value) => ({ value: String(value), label: String(value) })),
    [yearsDescending],
  );
  const { edges: yearScrollEdges, scrollByDirection: scrollYears } = useHorizontalScroll(
    yearTrackEl,
    { dependencyKey: yearsDescending.join(",") },
  );

  // First solves are all accepted, so a solid bubble reads better than a one-colour donut.
  const mode: Mode = firstOnly ? "tint" : pickedMode;
  const noun = firstOnly ? "first solve" : "submission";

  if (matrix.days.length === 0) return null;

  const year =
    pickedYear !== null && matrix.years.includes(pickedYear)
      ? pickedYear
      : matrix.years[matrix.years.length - 1];

  const byDate = new Map(matrix.days.map((day) => [day.date, day]));
  const yearPrefix = `${year}-`;
  const yearDays = matrix.days.filter((day) => day.date.startsWith(yearPrefix));
  const yearTotal = yearDays.reduce((sum, day) => sum + day.total, 0);

  // Lay the year out as one block per month (Sunday-first week columns by weekday rows),
  // with a gap between blocks so every dot clearly belongs to the label above it. A week
  // that spans two months is drawn in both blocks, each holding only its own days.
  const todayMs = Math.floor(Date.now() / DAY_MS) * DAY_MS;
  const lastDayMs = Date.parse(`${yearDays[yearDays.length - 1].date}T00:00:00Z`);
  const endMs = Math.min(Date.UTC(year, 11, 31), Math.max(todayMs, lastDayMs));

  const placed: PlacedDay[] = [];
  const monthLabels: Array<{ label: string; x: number }> = [];
  let cursorX = LEFT;
  for (let month = 0; month < 12; month += 1) {
    const monthStartMs = Date.UTC(year, month, 1);
    const fullMonthEndMs = Date.UTC(year, month + 1, 0);
    const firstSunday = utcSunday.floor(new Date(monthStartMs));
    const columns = utcSunday.count(firstSunday, new Date(fullMonthEndMs)) + 1;

    if (monthStartMs <= endMs) {
      const monthEndMs = Math.min(fullMonthEndMs, endMs);
      monthLabels.push({ label: MONTHS[month], x: cursorX });
      for (let ms = monthStartMs; ms <= monthEndMs; ms += DAY_MS) {
        const date = new Date(ms);
        const key = isoDay(ms);
        placed.push({
          date: key,
          x: cursorX + utcSunday.count(firstSunday, date) * PITCH + PITCH / 2,
          y: TOP + date.getUTCDay() * PITCH + PITCH / 2,
          cell: byDate.get(key),
        });
      }
    }
    cursorX += columns * PITCH + MONTH_GAP;
  }

  const radius = scaleSqrt()
    .domain([0, Math.max(matrix.maxTotal, 1)])
    .range([MIN_RADIUS, MAX_RADIUS])
    .clamp(true);

  const width = cursorX - MONTH_GAP + 4;
  const height = TOP + 7 * PITCH + 4;

  const note =
    firstOnly && firstAccepted
      ? firstAccepted.known < firstAccepted.total
        ? `${firstAccepted.known} of ${firstAccepted.total} solved problems have a known first-solve date; the rest are not drawn.`
        : null
      : matrix.splitDays === 0
        ? "This platform reports daily volume only, so pass/fail is not shown."
        : matrix.splitDays < matrix.days.length
          ? `Pass/fail split is known for ${plural(matrix.splitDays, "recent active day")}; older days show volume only.`
          : null;

  return (
    <section className={styles.panel} aria-labelledby="bubble-calendar-title">
      <div className={styles.header}>
        <h2 id="bubble-calendar-title">{title}</h2>
        <span className={styles.summary}>
          {plural(yearTotal, noun)} on {plural(yearDays.length, "active day")} in {year}
        </span>
      </div>

      <div className={styles.controls}>
        {firstAccepted ? (
          <label className={styles.filter}>
            <span>Show</span>
            <ThemedSelect<Filter>
              label="Which submissions to show"
              value={filter}
              options={FILTER_OPTIONS}
              onChange={(next) => {
                setFilter(next);
                setActiveDate(null);
              }}
            />
          </label>
        ) : null}

        {matrix.years.length > 1 ? (
          <>
            <label className={`${styles.filter} ${styles.yearSelect}`}>
              <span>Year</span>
              <ThemedSelect<string>
                label="Select year"
                value={String(year)}
                options={yearOptions}
                maxVisible={yearsDescending.length > 6 ? 6 : undefined}
                onChange={(next) => {
                  setPickedYear(Number(next));
                  setActiveDate(null);
                }}
              />
            </label>

            <div
              className={`${styles.yearScroller}${
                yearScrollEdges.scrollable ? ` ${styles.yearScrollerScrollable}` : ""
              }${yearScrollEdges.left ? ` ${styles.yearScrollerLeft}` : ""}${
                yearScrollEdges.right ? ` ${styles.yearScrollerRight}` : ""
              }`}
            >
              <div
                ref={setYearTrackEl}
                className={styles.yearTrack}
                role="group"
                aria-label="Year"
              >
                {yearsDescending.map((value) => (
                  <button
                    key={value}
                    type="button"
                    className={`${styles.chip} ${value === year ? styles.chipActive : ""}`}
                    aria-pressed={value === year}
                    onClick={() => setPickedYear(value)}
                  >
                    {value}
                  </button>
                ))}
              </div>

              {yearScrollEdges.left ? (
                <button
                  type="button"
                  className={`${styles.yearScrollBtn} ${styles.yearScrollPrev}`}
                  aria-label="Scroll years left"
                  onClick={() => scrollYears(-1)}
                >
                  <svg viewBox="0 0 12 12" aria-hidden="true">
                    <path d="M7.5 2.5 4 6l3.5 3.5" />
                  </svg>
                </button>
              ) : null}

              {yearScrollEdges.right ? (
                <button
                  type="button"
                  className={`${styles.yearScrollBtn} ${styles.yearScrollNext}`}
                  aria-label="Scroll years right"
                  onClick={() => scrollYears(1)}
                >
                  <svg viewBox="0 0 12 12" aria-hidden="true">
                    <path d="M4.5 2.5 8 6l-3.5 3.5" />
                  </svg>
                </button>
              ) : null}
            </div>
          </>
        ) : null}

        {!firstOnly && matrix.splitDays > 0 ? (
          <div className={styles.group} role="group" aria-label="Pass/fail style">
            {(["donut", "tint"] as const).map((value) => (
              <button
                key={value}
                type="button"
                className={`${styles.chip} ${value === mode ? styles.chipActive : ""}`}
                aria-pressed={value === mode}
                onClick={() => setMode(value)}
              >
                {value === "donut" ? "Donut" : "Pass-rate tint"}
              </button>
            ))}
          </div>
        ) : null}
      </div>

      <div className={styles.scroll}>
        <svg
          className={styles.svg}
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={`${firstOnly ? "First-solve" : "Submission"} calendar for ${year}: ${plural(yearTotal, noun)} on ${plural(yearDays.length, "active day")}`}
          onPointerLeave={(event) => {
            if (event.pointerType === "mouse") setActiveDate(null);
          }}
        >
          {monthLabels.map((month) => (
            <text key={month.label} x={month.x} y={12} className={styles.axis}>
              {month.label}
            </text>
          ))}
          {WEEKDAY_LABELS.map(([row, label]) => (
            <text
              key={label}
              x={0}
              y={TOP + row * PITCH + PITCH / 2}
              dominantBaseline="central"
              className={styles.axis}
            >
              {label}
            </text>
          ))}

          {placed.map(({ date, x, y, cell }) => (
            <g
              key={date}
              transform={`translate(${x} ${y})`}
              onPointerEnter={() => setActiveDate(date)}
              onClick={() => setActiveDate(date)}
            >
              <circle r={PITCH / 2} fill="transparent" />
              {cell ? (
                <DayMark cell={cell} radius={radius(cell.total)} mode={mode} />
              ) : (
                <circle r={1.6} fill="var(--line)" />
              )}
              {activeDate === date ? (
                <circle
                  r={(cell ? radius(cell.total) : 1.6) + 1.6}
                  fill="none"
                  stroke="var(--sk-ink)"
                  strokeWidth={1.4}
                />
              ) : null}
            </g>
          ))}
        </svg>
      </div>

      <p className={styles.caption} aria-live="polite">
        {activeDate
          ? describeDay(activeDate, byDate.get(activeDate), firstOnly)
          : "Hover or tap a day for details."}
      </p>

      <div className={styles.legend}>
        {!firstOnly && matrix.splitDays > 0 ? (
          <>
            <span className={styles.legendItem}>
              <span className={`${styles.dot} ${styles.dotOk}`} aria-hidden="true" />
              Accepted
            </span>
            <span className={styles.legendItem}>
              <span className={`${styles.dot} ${styles.dotFail}`} aria-hidden="true" />
              Failed
            </span>
          </>
        ) : null}
        {firstOnly ? (
          <span className={styles.legendItem}>
            <span className={`${styles.dot} ${styles.dotOk}`} aria-hidden="true" />
            Problem solved for the first time
          </span>
        ) : (
          <span className={styles.legendItem}>
            <span className={`${styles.dot} ${styles.dotNone}`} aria-hidden="true" />
            Volume only
          </span>
        )}
        <span className={styles.legendItem}>
          Bigger bubble = more {firstOnly ? "first solves" : "submissions"}
        </span>
        {!firstOnly ? (
          <span className={styles.legendItem}>
            <span className={`${styles.dot} ${styles.dotPulse}`} aria-hidden="true" />
            Pulse = current streak / busiest day
          </span>
        ) : null}
      </div>

      {note ? <p className={styles.note}>{note}</p> : null}
    </section>
  );
}
