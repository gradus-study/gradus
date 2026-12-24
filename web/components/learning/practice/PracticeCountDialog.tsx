"use client";
// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Choosing how many questions a practice set asks.
 *
 * Preset chips cover the usual answer (5, 10, 15, 20) and the stepper covers
 * everything else within 1–20. When the caller knows how many questions are
 * actually available it passes `max` (and `available` for the hint), so the
 * sheet never offers more than it can serve and never truncates silently.
 * The remembered value is written by the caller when practice starts, so
 * opening and closing the sheet changes nothing.
 */

import { useId, useRef, useState, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { Minus, Plus } from "lucide-react";

import {
  PRACTICE_COUNT_MAX,
  PRACTICE_COUNT_MIN,
  clampPracticeCount,
} from "@/lib/practice-count";
import { Dialog } from "@/shared/ui";

const PRESETS = [5, 10, 15, 20] as const;

export function PracticeCountDialog({
  open,
  title,
  description,
  initialCount,
  max = PRACTICE_COUNT_MAX,
  available,
  onClose,
  onStart,
}: {
  open: boolean;
  title: string;
  description?: string;
  initialCount: number;
  /** Highest count this set can serve; presets above it are unavailable. */
  max?: number;
  /** How many questions are on offer, shown under the stepper. */
  available?: number;
  onClose: () => void;
  onStart: (count: number) => void;
}) {
  const { t } = useTranslation();
  const limit = Math.max(PRACTICE_COUNT_MIN, Math.min(PRACTICE_COUNT_MAX, max));
  const clamp = (value: unknown) => Math.min(limit, clampPracticeCount(value));
  // The caller remounts this sheet (via `key`) each time it opens, so the
  // initial state is the remembered preference for that opening.
  const [count, setCount] = useState(() => clamp(initialCount));
  const [draft, setDraft] = useState(() => String(clamp(initialCount)));
  const inputId = useId();
  const groupRef = useRef<HTMLDivElement>(null);
  const selectable = PRESETS.filter((preset) => preset <= limit);

  function choose(value: number) {
    const next = clamp(value);
    setCount(next);
    setDraft(String(next));
  }

  function commitDraft() {
    const next = clamp(draft);
    setCount(next);
    setDraft(String(next));
    return next;
  }

  function onGroupKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const forward = event.key === "ArrowRight" || event.key === "ArrowDown";
    const backward = event.key === "ArrowLeft" || event.key === "ArrowUp";
    if (!forward && !backward) return;
    event.preventDefault();
    const at = selectable.indexOf(count as (typeof PRESETS)[number]);
    // Between presets the arrows move to the next preset in that direction,
    // not back to the start of the row.
    const next =
      at >= 0
        ? selectable[Math.min(selectable.length - 1, Math.max(0, at + (forward ? 1 : -1)))]
        : forward
          ? selectable.find((preset) => preset > count)
          : [...selectable].reverse().find((preset) => preset < count);
    if (next === undefined) return;
    choose(next);
    groupRef.current
      ?.querySelectorAll<HTMLElement>('[role="radio"]')
      [PRESETS.indexOf(next)]?.focus();
  }

  return (
    <Dialog
      open={open}
      title={title}
      description={description}
      onClose={onClose}
      size="sm"
      closeLabel={t("Close")}
      footer={
        <>
          <button
            type="button"
            onClick={onClose}
            className="inline-flex min-h-11 items-center justify-center rounded-xl border border-border px-4 text-sm font-medium hover:bg-muted"
          >
            {t("Cancel")}
          </button>
          <button
            type="button"
            onClick={() => onStart(commitDraft())}
            className="inline-flex min-h-11 items-center justify-center rounded-xl bg-primary px-5 text-sm font-medium text-primary-foreground hover:bg-[var(--primary-hover)]"
          >
            {t("Start practice")}
          </button>
        </>
      }
    >
      <div className="space-y-5">
        <div
          ref={groupRef}
          role="radiogroup"
          aria-label={t("Presets")}
          onKeyDown={onGroupKeyDown}
          className="grid grid-cols-4 gap-2"
        >
          {PRESETS.map((preset) => {
            const selected = count === preset;
            const offered = preset <= limit;
            return (
              <button
                key={preset}
                type="button"
                role="radio"
                aria-checked={selected}
                aria-disabled={offered ? undefined : true}
                data-autofocus={selected || undefined}
                tabIndex={
                  selected ||
                  (!selectable.includes(count as (typeof PRESETS)[number]) && preset === selectable[0])
                    ? 0
                    : -1
                }
                onClick={() => offered && choose(preset)}
                className={`inline-flex min-h-11 items-center justify-center rounded-xl border text-sm tabular-nums ${
                  selected
                    ? "border-primary bg-primary/5 font-semibold text-foreground"
                    : "border-border text-muted-foreground hover:bg-muted"
                } ${offered ? "" : "cursor-not-allowed opacity-40 hover:bg-transparent"}`}
              >
                {preset}
              </button>
            );
          })}
        </div>

        <div className="flex items-center justify-between gap-4">
          <label htmlFor={inputId} className="text-sm font-medium">
            {t("Number of questions")}
          </label>
          <div className="flex items-center gap-2">
            <button
              type="button"
              aria-label={t("Fewer questions")}
              aria-controls={inputId}
              aria-disabled={count <= PRACTICE_COUNT_MIN || undefined}
              onClick={() => count > PRACTICE_COUNT_MIN && choose(count - 1)}
              className="inline-flex h-11 w-11 items-center justify-center rounded-xl border border-border hover:bg-muted aria-disabled:opacity-40"
            >
              <Minus size={16} aria-hidden />
            </button>
            <input
              id={inputId}
              type="number"
              inputMode="numeric"
              min={PRACTICE_COUNT_MIN}
              max={limit}
              step={1}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onBlur={commitDraft}
              onKeyDown={(event) => {
                if (event.key === "Enter") commitDraft();
              }}
              className="h-11 w-16 rounded-xl border border-border bg-background text-center text-sm tabular-nums outline-hidden focus:border-primary"
            />
            <button
              type="button"
              aria-label={t("More questions")}
              aria-controls={inputId}
              aria-disabled={count >= limit || undefined}
              onClick={() => count < limit && choose(count + 1)}
              className="inline-flex h-11 w-11 items-center justify-center rounded-xl border border-border hover:bg-muted aria-disabled:opacity-40"
            >
              <Plus size={16} aria-hidden />
            </button>
          </div>
        </div>
        <p className="text-xs text-muted-foreground">
          {available === undefined
            ? t("Up to {{count}} questions.", { count: limit })
            : t("{{count}} questions available.", { count: available })}
        </p>
      </div>
    </Dialog>
  );
}
