"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import Link from "next/link";
import { ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { QuestionSource } from "@/lib/question-sources-api";
import { needsCheck } from "@/lib/question-sources";
import { EnableSwitch } from "./EnableSwitch";

export const sourceHref = (sourceId: string) => `/admin/question-sources?source=${encodeURIComponent(sourceId)}`;

/**
 * The overview: one row per source with what a new administrator needs at a glance (name, whether
 * students get it, how many questions and how many of them count), the 「待核对」 badge for page ranges that need
 * a look, and the way into its detail.
 */
export function SourceList({
  sources,
  busyId,
  onToggleEnabled,
  onCheckRanges,
}: {
  sources: QuestionSource[];
  busyId: string | null;
  onToggleEnabled: (source: QuestionSource) => void;
  /** Opens the source's editor with the page-range section expanded. */
  onCheckRanges: (source: QuestionSource) => void;
}) {
  const { t } = useTranslation();
  const exercises = (s: QuestionSource): { text: string; review: string } | null => {
    if (s.exercise_index === undefined) return null;
    const index = s.exercise_index;
    if (index === null) return { text: t("Exercises not found yet"), review: "" };
    if (index.status === "building") return { text: t("Finding exercises…"), review: "" };
    if (index.status === "failed") return { text: t("Exercises could not be found in this book"), review: "" };
    return {
      text: t("{{chapters}} chapters, {{problems}} exercises, {{answers}} answers matched", {
        chapters: index.chapters,
        problems: index.problems,
        answers: index.answers_matched,
      }),
      review: index.needs_review.length
        ? t("Needs a manual check: {{chapters}}", { chapters: index.needs_review.join(", ") })
        : "",
    };
  };
  const counts = (s: QuestionSource) =>
    s.item_count === 0
      ? t("No questions yet")
      : s.gradable_count === undefined
        ? t("{{n}} questions", { n: s.item_count })
        : t("{{total}} questions, {{scorable}} scorable", { total: s.item_count, scorable: s.gradable_count });

  return (
    <div>
      <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-card" data-testid="source-list">
        {sources.map((s) => (
          <li key={s.source_id} className="relative flex items-center gap-3 px-4 py-3 transition-colors hover:bg-muted/60">
            <div className="min-w-0 flex-1">
              {/* The link covers the whole row; the switch sits above it. */}
              <Link
                href={sourceHref(s.source_id)}
                className="break-words text-sm font-medium text-foreground after:absolute after:inset-0 after:content-[''] focus-visible:outline-hidden focus-visible:after:rounded-xl focus-visible:after:ring-2 focus-visible:after:ring-inset focus-visible:after:ring-ring"
              >
                {s.name}
              </Link>
              <p className="mt-0.5 text-sm tabular-nums text-muted-foreground">{counts(s)}</p>
              <ExerciseStatus status={exercises(s)} />
            </div>
            {needsCheck(s) && (
              <button
                type="button"
                onClick={() => onCheckRanges(s)}
                aria-label={t("Needs review: open the page ranges of {{name}}", { name: s.name })}
                className="relative z-10 inline-flex min-h-11 shrink-0 items-center rounded-full border border-warning/40 bg-warning-surface px-3 text-xs font-medium text-warning-foreground hover:bg-warning/15 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
              >
                {t("Needs review")}
              </button>
            )}
            <EnableSwitch
              className="relative z-10"
              enabled={s.enabled}
              busy={busyId === s.source_id}
              onToggle={() => onToggleEnabled(s)}
            />
            <ChevronRight aria-hidden size={16} className="shrink-0 text-muted-foreground" />
          </li>
        ))}
      </ul>
      <p className="mt-3 text-sm text-muted-foreground">
        {t("Scorable: questions whose answer the program can mark right or wrong; they count toward a student's mastery.")}
      </p>
    </div>
  );
}

/** The exercise-index line under a source: what the background extraction found, and what needs a check. */
function ExerciseStatus({ status }: { status: { text: string; review: string } | null }) {
  if (!status) return null;
  return (
    <p className="mt-0.5 text-sm tabular-nums text-muted-foreground" data-testid="exercise-index-status">
      {status.text}
      {status.review && <span className="block text-warning-foreground">{status.review}</span>}
    </p>
  );
}
