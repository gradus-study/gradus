"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useEffect, useId, useRef } from "react";
import { Plus, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { PageRangesDraft, RangeProblem, RangeRow, RangeValidation } from "@/lib/question-sources-pages";

const fieldClass =
  "min-h-11 w-20 rounded-lg border border-input bg-background px-2 text-sm tabular-nums text-foreground " +
  "placeholder:text-muted-foreground focus:outline-hidden focus-visible:ring-2 focus-visible:ring-ring";
const linkButton =
  "min-h-11 rounded-lg px-2 text-sm font-medium text-foreground hover:bg-muted " +
  "focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring";
const removeButton =
  "inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-muted-foreground " +
  "hover:bg-muted hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring";

/** The message under a row; plain words and the next step, rendered through i18n. */
function ProblemText({ problem }: { problem: RangeProblem | null }) {
  const { t } = useTranslation();
  if (!problem) return null;
  switch (problem.kind) {
    case "partial":
      return <>{t("Enter both page numbers, or remove this range.")}</>;
    case "integer":
      return <>{t("Page numbers are whole numbers.")}</>;
    case "belowOne":
      return <>{t("Page numbers start at 1.")}</>;
    case "beyondBook":
      return <>{t("This book has {{count}} pages.", { count: problem.pageCount })}</>;
    case "order":
      return <>{t("The first page cannot come after the last.")}</>;
    case "overlap":
      return <>{t("Overlaps with range {{n}}.", { n: problem.row })}</>;
  }
}

function OriginNote({ origin }: { origin: RangeRow["origin"] }) {
  const { t } = useTranslation();
  return (
    <span className="text-xs text-muted-foreground">
      {origin === "auto" ? t("Auto-detected") : t("Entered by hand")}
    </span>
  );
}

export interface AnswerPagesEditorProps {
  draft: PageRangesDraft;
  onChange: (draft: PageRangesDraft) => void;
  validation: RangeValidation;
  /** Whether to show the per-row messages (after a save attempt). */
  showProblems: boolean;
  /** Increments on a failed save: focuses the first bad field. */
  focusToken: number;
}

/**
 * The answer pages printed inside the question book (「就在这本书里」): one 起–止 row per range and 「再加一段」.
 * Page numbers are the PDF pages the reader shows (1-based); who entered a range shows beside it, and editing a
 * detected row turns it into a hand-entered one.
 */
export function AnswerPagesEditor({ draft, onChange, validation, showProblems, focusToken }: AnswerPagesEditorProps) {
  const { t } = useTranslation();
  const root = useRef<HTMLDivElement>(null);
  const ids = useId();
  const answerError = (index: number) => `${ids}-answer-${index}-error`;

  useEffect(() => {
    if (!focusToken) return;
    root.current?.querySelector<HTMLInputElement>('[aria-invalid="true"]')?.focus();
  }, [focusToken]);

  const patchAnswer = (index: number, patch: Partial<RangeRow>) => {
    const current = draft.answer[index];
    const edited = Object.entries(patch).some(([key, value]) => current[key as keyof RangeRow] !== value);
    onChange({
      ...draft,
      answer: draft.answer.map((row, i) =>
        i === index
          ? {
              ...row,
              ...patch,
              // Editing a detected range makes it the administrator's.
              ...(edited && row.origin === "auto" ? { origin: "manual" as const, confidence: null } : {}),
            }
          : row,
      ),
    });
  };

  return (
    <div ref={root} className="space-y-2" data-testid="answer-pages">
      <ul className="space-y-3">
        {draft.answer.map((row, index) => (
          <li key={index} data-testid={`answer-range-${index}`}>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm text-muted-foreground">{t("Answers on pages")}</span>
              <input
                inputMode="numeric"
                autoComplete="off"
                aria-label={t("Answer range {{n}} first page", { n: index + 1 })}
                aria-invalid={showProblems && validation.answer[index] ? true : false}
                aria-describedby={showProblems && validation.answer[index] ? answerError(index) : undefined}
                className={fieldClass}
                value={row.start}
                placeholder={t("first")}
                onChange={(event) => patchAnswer(index, { start: event.target.value })}
              />
              <span aria-hidden="true" className="text-muted-foreground">
                –
              </span>
              <input
                inputMode="numeric"
                autoComplete="off"
                aria-label={t("Answer range {{n}} last page", { n: index + 1 })}
                aria-invalid={showProblems && validation.answer[index] ? true : false}
                aria-describedby={showProblems && validation.answer[index] ? answerError(index) : undefined}
                className={fieldClass}
                value={row.end}
                placeholder={t("last")}
                onChange={(event) => patchAnswer(index, { end: event.target.value })}
              />
              <OriginNote origin={row.origin} />
              {draft.answer.length > 1 && (
                <button
                  type="button"
                  aria-label={t("Remove answer range {{n}}", { n: index + 1 })}
                  className={`${removeButton} ml-auto`}
                  onClick={() => onChange({ ...draft, answer: draft.answer.filter((_, i) => i !== index) })}
                >
                  <X aria-hidden size={16} />
                </button>
              )}
            </div>
            {showProblems && validation.answer[index] && (
              <p id={answerError(index)} role="alert" className="mt-1 text-xs text-destructive">
                <ProblemText problem={validation.answer[index]} />
              </p>
            )}
          </li>
        ))}
      </ul>
      <button
        type="button"
        className={linkButton}
        onClick={() =>
          onChange({ ...draft, answer: [...draft.answer, { start: "", end: "", origin: "manual", confidence: null }] })
        }
      >
        <Plus aria-hidden size={14} className="mr-1 inline" />
        {t("Add another range")}
      </button>
    </div>
  );
}
