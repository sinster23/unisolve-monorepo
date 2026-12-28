"use client";

import { useMemo, useState } from "react";
import { formatAbsoluteTime, formatRelativeTime } from "@/lib/format";
import { iconUrlFor } from "@/lib/svg-cache";
import {
  buildSubmissionRows,
  filterOptions,
  filterSubmissions,
  sortSubmissions,
  type ResultFilter,
  type SortOrder,
  type SubmissionFilters,
} from "@/lib/submissions";
import type { Difficulty, PlatformData } from "@/lib/types";
import { languageSearchKeywords, topicSearchKeywords } from "@/lib/unified-analytics";
import {
  useBackgroundLanguageGrouping,
  useBackgroundTopicGrouping,
} from "@/lib/use-background-grouping";
import { PlatformBadge } from "./PlatformBadge";
import { isHttpUrl } from "./RecentActivity";
import styles from "./SubmissionsPage.module.css";
import { ThemedSelect, type ThemedSelectOption } from "./ThemedSelect";

const ALL = "__all__";
const PAGE_SIZE = 50;
const MAX_TOPIC_CHIPS = 3;
const MAX_DROPDOWN_ENTRIES = 6;

const DIFFICULTY_LABEL: Record<Difficulty, string> = {
  easy: "Easy",
  medium: "Medium",
  hard: "Hard",
  unknown: "Unclassified",
};

const RESULT_OPTIONS: Array<ThemedSelectOption<ResultFilter>> = [
  { value: "all", label: "All results" },
  { value: "accepted", label: "Accepted" },
  { value: "failed", label: "Not accepted" },
];

const SORT_OPTIONS: Array<ThemedSelectOption<SortOrder>> = [
  { value: "newest", label: "Newest first" },
  { value: "oldest", label: "Oldest first" },
];

const DIFFICULTY_OPTIONS: Array<ThemedSelectOption<string>> = [
  { value: ALL, label: "All difficulties" },
  { value: "easy", label: "Easy" },
  { value: "medium", label: "Medium" },
  { value: "hard", label: "Hard" },
  { value: "unknown", label: "Unclassified" },
];

function withAll(
  label: string,
  values: string[],
  keywordsFor?: (value: string) => string[],
): Array<ThemedSelectOption<string>> {
  return [
    { value: ALL, label },
    ...values.map((value) => ({
      value,
      label: value,
      keywords: keywordsFor ? keywordsFor(value) : undefined,
    })),
  ];
}

export interface SubmissionsPageProps {
  snapshots: PlatformData[];
  platformIcons?: Record<string, string>;
  onBack: () => void;
}

/** Every loaded submission across platforms, with filters and date sorting. */
export default function SubmissionsPage({
  snapshots,
  platformIcons,
  onBack,
}: SubmissionsPageProps) {
  const [platform, setPlatform] = useState(ALL);
  const [result, setResult] = useState<ResultFilter>("all");
  const [language, setLanguage] = useState(ALL);
  const [topic, setTopic] = useState(ALL);
  const [difficulty, setDifficulty] = useState(ALL);
  const [order, setOrder] = useState<SortOrder>("newest");
  const [shown, setShown] = useState(PAGE_SIZE);

  // Two independent background loops off the main render pass: rows and filters render
  // immediately with raw values and auto-update as grouping finishes in the background.
  const { groupedMap: topicMap, normalize: normalizeTopic } = useBackgroundTopicGrouping(snapshots);
  const { groupedMap: languageMap, normalize: normalizeLanguage } =
    useBackgroundLanguageGrouping(snapshots);

  const activeLanguage = language === ALL ? ALL : (languageMap[language] ?? language);
  const activeTopic = topic === ALL ? ALL : (topicMap[topic] ?? topic);

  const allRows = useMemo(
    () => buildSubmissionRows(snapshots, { normalizeTopic, normalizeLanguage }),
    [snapshots, normalizeTopic, normalizeLanguage],
  );
  const options = useMemo(() => filterOptions(allRows), [allRows]);

  const platformOptions = useMemo(
    () => withAll("All platforms", options.platforms),
    [options.platforms],
  );
  const languageOptions = useMemo(
    () => withAll("All languages", options.languages, languageSearchKeywords),
    [options.languages],
  );
  const topicOptions = useMemo(
    () => withAll("All topics", options.topics, topicSearchKeywords),
    [options.topics],
  );

  const filters: SubmissionFilters = {
    platforms: platform === ALL ? [] : [platform],
    result,
    languages: activeLanguage === ALL ? [] : [activeLanguage],
    topics: activeTopic === ALL ? [] : [activeTopic],
    difficulties: difficulty === ALL ? [] : [difficulty as Difficulty],
  };
  const filtered = useMemo(
    () => sortSubmissions(filterSubmissions(allRows, filters), order),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [allRows, platform, result, activeLanguage, activeTopic, difficulty, order],
  );

  const filtersActive =
    platform !== ALL ||
    result !== "all" ||
    language !== ALL ||
    topic !== ALL ||
    difficulty !== ALL;

  // Changing any filter or the sort goes back to the first page of results.
  const change =
    <T,>(set: (value: T) => void) =>
    (value: T) => {
      set(value);
      setShown(PAGE_SIZE);
    };

  const clearFilters = () => {
    setPlatform(ALL);
    setResult("all");
    setLanguage(ALL);
    setTopic(ALL);
    setDifficulty(ALL);
    setShown(PAGE_SIZE);
  };

  const visible = filtered.slice(0, shown);

  return (
    <article className={`platform-panel ${styles.page}`}>
      <div className={styles.top}>
        <h2>Submissions</h2>
        <sakuga-button className="compact-button" onClick={onBack}>
          ← Back to dashboard
        </sakuga-button>
      </div>

      <div className={styles.filters}>
        <div className={styles.field}>
          <span>Platform</span>
          <ThemedSelect
            label="Filter by platform"
            value={platform}
            options={platformOptions}
            onChange={change(setPlatform)}
            searchable={platformOptions.length > MAX_DROPDOWN_ENTRIES}
            searchPlaceholder="Search platforms…"
            maxVisible={
              platformOptions.length > MAX_DROPDOWN_ENTRIES ? MAX_DROPDOWN_ENTRIES : undefined
            }
          />
        </div>
        <div className={styles.field}>
          <span>Result</span>
          <ThemedSelect
            label="Filter by result"
            value={result}
            options={RESULT_OPTIONS}
            onChange={change(setResult)}
          />
        </div>
        <div className={styles.field}>
          <span>Language</span>
          <ThemedSelect
            label="Filter by language"
            value={activeLanguage}
            options={languageOptions}
            onChange={change(setLanguage)}
            searchable={languageOptions.length > MAX_DROPDOWN_ENTRIES}
            searchPlaceholder="Search languages…"
            maxVisible={
              languageOptions.length > MAX_DROPDOWN_ENTRIES ? MAX_DROPDOWN_ENTRIES : undefined
            }
          />
        </div>
        <div className={styles.field}>
          <span>Topic</span>
          <ThemedSelect
            label="Filter by topic"
            value={activeTopic}
            options={topicOptions}
            onChange={change(setTopic)}
            searchable={topicOptions.length > MAX_DROPDOWN_ENTRIES}
            searchPlaceholder="Search topics…"
            maxVisible={
              topicOptions.length > MAX_DROPDOWN_ENTRIES ? MAX_DROPDOWN_ENTRIES : undefined
            }
          />
        </div>
        <div className={styles.field}>
          <span>Difficulty</span>
          <ThemedSelect
            label="Filter by difficulty"
            value={difficulty}
            options={DIFFICULTY_OPTIONS}
            onChange={change(setDifficulty)}
          />
        </div>
        <div className={styles.field}>
          <span>Sort by date</span>
          <ThemedSelect
            label="Sort by date"
            value={order}
            options={SORT_OPTIONS}
            onChange={change(setOrder)}
          />
        </div>
      </div>

      <div className={styles.summary}>
        <span>
          {filtered.length} of {allRows.length} submissions
        </span>
        {filtersActive ? (
          <button type="button" className={styles.clear} onClick={clearFilters}>
            Clear filters
          </button>
        ) : null}
      </div>

      {visible.length === 0 ? (
        <p className={styles.empty}>
          {allRows.length === 0
            ? "No submissions loaded yet."
            : "No submissions match these filters."}
        </p>
      ) : (
        <ul className="recent__list">
          {visible.map((row) => (
            <li
              key={row.id}
              className={`recent-row ${styles.row} ${row.accepted ? styles.rowOk : styles.rowFail}`}
            >
              <PlatformBadge
                platform={row.platform}
                iconUrl={iconUrlFor(row.platform, platformIcons)}
              />

              <div className="recent-row__body">
                <p className="recent-row__title">
                  {isHttpUrl(row.url) ? (
                    <a href={row.url} target="_blank" rel="noopener noreferrer">
                      {row.title}
                    </a>
                  ) : (
                    row.title
                  )}
                </p>
                <p className="recent-row__meta" title={formatAbsoluteTime(row.at)}>
                  <span className="recent-row__platform">{row.platform}</span>
                  {row.language ? ` · ${row.language}` : ""}
                  {` · ${formatRelativeTime(row.at)}`}
                </p>
                <div className={styles.chips}>
                  <span className={`${styles.chip} ${styles[row.difficulty]}`}>
                    {DIFFICULTY_LABEL[row.difficulty]}
                  </span>
                  {row.topics.slice(0, MAX_TOPIC_CHIPS).map((name) => (
                    <span key={name} className={styles.chip}>
                      {name}
                    </span>
                  ))}
                  {row.topics.length > MAX_TOPIC_CHIPS ? (
                    <span className={styles.chip}>+{row.topics.length - MAX_TOPIC_CHIPS}</span>
                  ) : null}
                </div>
              </div>

              <span
                className={`recent-row__status ${
                  row.accepted ? "recent-row__status--ok" : "recent-row__status--fail"
                }`}
              >
                {row.accepted ? "Accepted" : row.status}
              </span>
            </li>
          ))}
        </ul>
      )}

      {filtered.length > shown ? (
        <div className={styles.more}>
          <sakuga-button className="compact-button" onClick={() => setShown((count) => count + PAGE_SIZE)}>
            Show more ({filtered.length - shown} left)
          </sakuga-button>
        </div>
      ) : null}
    </article>
  );
}
