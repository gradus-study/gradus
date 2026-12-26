// Modified by the Gradus project, 2026.
"use client";

import { ChevronDown, ChevronLeft, ChevronRight, Pencil } from "lucide-react";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import InlineMarkdown from "@/components/common/InlineMarkdown";
import { useCardSubmission } from "@/hooks/use-card-submission";
import { REPLY_NOT_DELIVERED } from "@/lib/ask-user-state";
import type {
  AskUserAnswer,
  AskUserCardData,
  AskUserPayload,
  AskUserQuestion,
} from "@/core/turn/ask-user-card";

/**
 * Render the ``ask_user`` card.
 *
 * Both visual modes are drawn on the same shell — same radius, border and
 * padding — so answering does not swap one panel for another: the question
 * fades to muted, the answer takes its place, and the card keeps its spot in
 * the message stream. Switches from ``interactive`` (the agent is still
 * paused) to ``resolved`` (the user has submitted) once a ``progress`` event
 * with ``ask_user_resolved=true`` arrives in the message events.
 */
export const AskUserOptions = memo(function AskUserOptions({
  data,
  onSubmit,
  collapsible,
  defaultCollapsed,
}: {
  data: AskUserCardData;
  /**
   * Deliver the answers. Resolving ``false`` means they never reached a turn
   * that was waiting for them, and the card returns to editable so the
   * learner can try again — a submission that cannot succeed must not look
   * like one still in flight.
   */
  onSubmit: (payload: {
    text?: string;
    answers?: Array<{ questionId: string; text: string }>;
    turnId?: string;
  }) => void | boolean | Promise<void | boolean>;
  /** When true, the resolved Q&A card renders with an inline toggle so
   * the user can hide / show the question + answer summary. Off by default:
   * an answered exchange is two short lines, so folding it away costs more
   * than it saves. Research turns it on to clear the bubble for the outline
   * editor once the outline takes over. */
  collapsible?: boolean;
  /** Only honoured when ``collapsible`` is true. */
  defaultCollapsed?: boolean;
}) {
  if (data.resolved) {
    return (
      <ResolvedAskUserCard
        payload={data.payload}
        answers={data.answers ?? []}
        collapsible={collapsible ?? false}
        defaultCollapsed={defaultCollapsed ?? false}
      />
    );
  }
  return (
    <InteractiveAskUserCard
      // What the learner has picked but not submitted belongs to the turn that asked. Another
      // version of the answer shows its card in the same place.
      key={data.turnId}
      payload={data.payload}
      turnId={data.turnId}
      onSubmit={onSubmit}
      streaming={data.streaming ?? false}
    />
  );
});
AskUserOptions.displayName = "AskUserOptions";

// ---------- interactive mode ----------

const InteractiveAskUserCard = memo(function InteractiveAskUserCard({
  payload,
  turnId,
  onSubmit,
  streaming = false,
}: {
  payload: AskUserPayload;
  turnId?: string;
  onSubmit: (payload: {
    text?: string;
    answers?: Array<{ questionId: string; text: string }>;
    turnId?: string;
  }) => void | boolean | Promise<void | boolean>;
  /** The model is still writing this card; see ``AskUserCardData``. */
  streaming?: boolean;
}) {
  const { t } = useTranslation();
  const totalQuestions = payload.questions.length;

  // Picked option labels per question. Single-select questions hold at
  // most one entry; multi-select questions accumulate toggled labels.
  const [picks, setPicks] = useState<Record<string, string[]>>({});
  // Sticky free-text draft per question. Preserved across option picks
  // and tab switches so the user never loses what they typed.
  const [customText, setCustomText] = useState<Record<string, string>>({});
  // Whether the free-text input is an active choice for a question.
  // Drives both textarea visibility and the "picked" visual state. On
  // multi-select questions it coexists with picked options.
  const [customSelected, setCustomSelected] = useState<Record<string, boolean>>(
    {},
  );
  const [activeIdx, setActiveIdx] = useState(0);
  // "In flight", not "done": the server may still decline these answers.
  const {
    sending: submitted,
    failed: submitFailed,
    failureMessage: submitFailureMessage,
    submit,
  } = useCardSubmission(onSubmit);
  // Same lock, two reasons: answers are in flight, or the question is not
  // finished being asked. Either way nothing on the card may be touched.
  const locked = submitted || streaming;

  const activeQuestion = payload.questions[activeIdx] ?? payload.questions[0];

  // Committed answer per question, derived from picks + free text.
  // Multi-select answers join labels with ", " — the same flat string
  // travels to the backend, so the ``{text, answers}`` submit protocol
  // is unchanged.
  const answers = useMemo(() => {
    const out: Record<string, string> = {};
    for (const q of payload.questions) {
      const picked = picks[q.id] ?? [];
      const custom = customSelected[q.id]
        ? (customText[q.id] ?? "").trim()
        : "";
      if (q.multi_select) {
        const parts = [...picked];
        if (custom) parts.push(custom);
        out[q.id] = parts.join(", ");
      } else {
        out[q.id] = customSelected[q.id] ? custom : (picked[0] ?? "");
      }
    }
    return out;
  }, [payload.questions, picks, customText, customSelected]);

  const allAnswered = useMemo(
    () =>
      payload.questions.every((q) => (answers[q.id] ?? "").trim().length > 0),
    [payload.questions, answers],
  );

  /**
   * Send one specific answer table, rather than whatever ``answers`` holds.
   *
   * A skip clears the current question and submits in the same click, and
   * ``setState`` has not landed by then — so the caller passes the table it
   * means, and "skipped" cannot go out carrying the pick it just cleared.
   */
  const submitAnswers = useCallback(
    (finalAnswers: Record<string, string>) => {
      const list: Array<{ questionId: string; text: string }> =
        payload.questions.map((q) => ({
          questionId: q.id,
          text: (finalAnswers[q.id] ?? "").trim(),
        }));
      // Always include a flat ``text`` synopsis for back-compat with any
      // older server path that only looks at ``text``.
      const flat = list
        .map(({ text }) => text)
        .filter(Boolean)
        .join(" | ");
      void submit({ text: flat, answers: list, ...(turnId ? { turnId } : {}) });
    },
    [payload.questions, turnId, submit],
  );

  const handleSubmit = useCallback(() => {
    if (locked) return;
    submitAnswers(answers);
  }, [locked, answers, submitAnswers]);

  const pickOption = useCallback(
    (question: AskUserQuestion, label: string) => {
      const qid = question.id;
      if (question.multi_select) {
        // Toggle — no auto-advance; the user may pick several.
        setPicks((prev) => {
          const cur = prev[qid] ?? [];
          const next = cur.includes(label)
            ? cur.filter((l) => l !== label)
            : [...cur, label];
          return { ...prev, [qid]: next };
        });
        return;
      }
      setPicks((prev) => ({ ...prev, [qid]: [label] }));
      setCustomSelected((prev) => ({ ...prev, [qid]: false }));
      // Single-select pick answers this question — hop to the next
      // unanswered one so the flow needs no extra "Next" click
      // (mirrors Claude Code's AskUserQuestion card).
      if (totalQuestions > 1) {
        for (let step = 1; step < totalQuestions; step++) {
          const j = (activeIdx + step) % totalQuestions;
          const other = payload.questions[j];
          if (other.id === qid) continue;
          if (!(answers[other.id] ?? "").trim()) {
            setActiveIdx(j);
            break;
          }
        }
      }
    },
    [totalQuestions, activeIdx, payload.questions, answers],
  );

  const selectCustom = useCallback((question: AskUserQuestion) => {
    setCustomSelected((prev) => ({ ...prev, [question.id]: true }));
    if (!question.multi_select) {
      // Mutually exclusive with option picks on single-select.
      setPicks((prev) => ({ ...prev, [question.id]: [] }));
    }
  }, []);

  const updateCustomText = useCallback((qid: string, text: string) => {
    setCustomText((prev) => ({ ...prev, [qid]: text }));
    setCustomSelected((prev) => ({ ...prev, [qid]: true }));
  }, []);

  /**
   * Decline the question on screen.
   *
   * On a multi-question card this means "not this one" — move on to whatever
   * is still unanswered. On the last (or only) question there is nothing left
   * to move to, so declining submits the card with this answer left empty,
   * which the backend renders back to the model as ``(skipped)``.
   */
  const skipQuestion = useCallback(() => {
    if (locked || !activeQuestion) return;
    const qid = activeQuestion.id;
    setPicks((prev) => ({ ...prev, [qid]: [] }));
    setCustomSelected((prev) => ({ ...prev, [qid]: false }));
    // Skip only ever walks forward. Wrapping round to a question the user
    // has already declined would bounce the card between two skipped
    // questions with no way out; reaching the end means there is nothing
    // left to ask, so the card submits and the unanswered ones go as
    // skipped.
    for (let j = activeIdx + 1; j < totalQuestions; j++) {
      if (!(answers[payload.questions[j].id] ?? "").trim()) {
        setActiveIdx(j);
        return;
      }
    }
    submitAnswers({ ...answers, [qid]: "" });
  }, [
    locked,
    activeQuestion,
    totalQuestions,
    activeIdx,
    payload.questions,
    answers,
    submitAnswers,
  ]);

  /**
   * Number keys pick the option carrying that number — what the badges are
   * advertising by being numbered at all.
   *
   * Bound on ``window`` because the card is never the focused element (the
   * composer usually is), so anything typed into a field, and anything with a
   * modifier, belongs to whatever has focus and is left alone.
   */
  useEffect(() => {
    if (locked || !activeQuestion || activeQuestion.options.length === 0) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.isContentEditable ||
          target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT")
      ) {
        return;
      }
      const picked = Number(event.key);
      if (
        !Number.isInteger(picked) ||
        picked < 1 ||
        picked > activeQuestion.options.length
      ) {
        return;
      }
      event.preventDefault();
      pickOption(activeQuestion, activeQuestion.options[picked - 1].label);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [locked, activeQuestion, pickOption]);

  // The question itself is the card's headline — no icon, no standing
  // instruction row. The status line below the intro only appears when there
  // is something to say that the card's own shape does not already say
  // (still being written, in flight, refused).
  const status = streaming
    ? t("Writing the question…")
    : submitted
      ? t("Sending your answers…")
      : submitFailed
        ? t(submitFailureMessage ?? REPLY_NOT_DELIVERED)
        : null;

  return (
    <div className="mt-3 rounded-xl border border-[var(--border)] bg-[var(--card)] px-3.5 py-3 shadow-[0_1px_2px_rgba(0,0,0,0.04),0_4px_14px_rgba(0,0,0,0.04)]">
      {payload.intro || totalQuestions === 0 ? (
        <div className="text-[12.5px] leading-snug text-[var(--muted-foreground)]">
          {payload.intro ? (
            <InlineMarkdown content={payload.intro} />
          ) : (
            t("Please answer to continue.")
          )}
        </div>
      ) : null}
      {status ? (
        <div
          className={
            "mt-0.5 text-[11px] " +
            (submitFailed
              ? "text-[var(--destructive)]"
              : "text-[var(--muted-foreground)]")
          }
        >
          {status}
        </div>
      ) : null}

      {totalQuestions > 1 ? (
        <div className="mt-2 flex flex-wrap gap-1">
          {payload.questions.map((q, idx) => {
            const isActive = idx === activeIdx;
            const answered = (answers[q.id] ?? "").trim().length > 0;
            return (
              <button
                key={q.id}
                type="button"
                onClick={() => setActiveIdx(idx)}
                disabled={locked}
                className={
                  "flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11.5px] font-medium transition-all " +
                  (isActive
                    ? "border-[var(--foreground)]/35 bg-[color-mix(in_srgb,var(--foreground)_5%,transparent)] text-[var(--foreground)]"
                    : "border-[var(--border)] bg-transparent text-[var(--muted-foreground)] hover:border-[var(--foreground)]/25 hover:text-[var(--foreground)]") +
                  " disabled:cursor-not-allowed disabled:opacity-60"
                }
              >
                <span
                  className={
                    "flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[10px] " +
                    (answered
                      ? "bg-[var(--primary)] text-[var(--primary-foreground)]"
                      : "bg-[var(--muted)]/60 text-[var(--muted-foreground)]")
                  }
                >
                  {answered ? "✓" : idx + 1}
                </span>
                <span className="max-w-[160px] truncate">
                  {q.header || q.prompt}
                </span>
              </button>
            );
          })}
        </div>
      ) : null}

      {activeQuestion ? (
        <QuestionBody
          key={activeQuestion.id}
          question={activeQuestion}
          pickedLabels={picks[activeQuestion.id] ?? []}
          customDraft={customText[activeQuestion.id] ?? ""}
          customSelected={!!customSelected[activeQuestion.id]}
          locked={locked}
          spaced={
            Boolean(payload.intro) || status !== null || totalQuestions > 1
          }
          onPickOption={(label) => pickOption(activeQuestion, label)}
          onSelectCustom={() => selectCustom(activeQuestion)}
          onCustomTextChange={(text) =>
            updateCustomText(activeQuestion.id, text)
          }
        />
      ) : (
        // A preview that has only its intro so far. Two muted bars stand in
        // for the question and its first option, so the card takes its place
        // in the thread at roughly the height it will settle at instead of
        // pushing the conversation down as each option arrives.
        <div className="mt-2 flex flex-col gap-1.5" aria-hidden>
          <div className="h-4 w-2/3 animate-pulse rounded bg-[color-mix(in_srgb,var(--foreground)_8%,transparent)]" />
          <div className="h-9 w-full animate-pulse rounded-xl bg-[color-mix(in_srgb,var(--foreground)_5%,transparent)]" />
        </div>
      )}

      <div className="mt-2 flex items-center justify-between gap-2 border-t border-[var(--border)]/60 pt-2">
        <div className="flex min-w-0 flex-1 items-center">
          {totalQuestions > 1 && activeIdx > 0 ? (
            <button
              type="button"
              onClick={() => setActiveIdx((idx) => Math.max(0, idx - 1))}
              disabled={locked}
              className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] bg-transparent px-2 py-1 text-[12px] font-medium text-[var(--foreground)] transition-colors hover:border-[var(--foreground)]/30 hover:bg-[color-mix(in_srgb,var(--foreground)_4%,transparent)] disabled:cursor-not-allowed disabled:opacity-40"
            >
              <ChevronLeft size={14} strokeWidth={2} />
              <span>{t("Previous question")}</span>
            </button>
          ) : (
            <div className="text-[11.5px] text-[var(--muted-foreground)]">
              {/* Only a multi-question card needs telling how its parts add
                  up; a single question says it with the Skip control alone. */}
              {streaming || totalQuestions < 2
                ? null
                : allAnswered
                  ? t("All questions answered.")
                  : t("Unanswered questions will be submitted as skipped.")}
            </div>
          )}
        </div>
        {/* Declining and answering are the same kind of act — both end this
            question — so Skip belongs beside Submit rather than in a band of
            its own above it. */}
        <div className="flex shrink-0 items-center gap-1.5">
          {activeQuestion ? (
            <button
              type="button"
              onClick={skipQuestion}
              disabled={locked}
              className="rounded-md border border-[var(--border)] px-2 py-1 text-[12px] font-medium text-[var(--muted-foreground)] transition-colors hover:border-[var(--foreground)]/30 hover:text-[var(--foreground)] disabled:cursor-not-allowed disabled:opacity-40"
            >
              {t("Skip")}
            </button>
          ) : null}
          {totalQuestions > 1 && activeIdx < totalQuestions - 1 ? (
            <button
              type="button"
              onClick={() =>
                setActiveIdx((idx) => Math.min(totalQuestions - 1, idx + 1))
              }
              disabled={locked}
              className="inline-flex items-center gap-1 rounded-md bg-[var(--primary)] px-2.5 py-1 text-[12px] font-medium text-[var(--primary-foreground)] hover:bg-[var(--primary-hover)] disabled:cursor-not-allowed disabled:opacity-40"
            >
              <span>{t("Next question")}</span>
              <ChevronRight size={14} strokeWidth={2} />
            </button>
          ) : (
            <button
              type="button"
              onClick={handleSubmit}
              disabled={locked}
              className="rounded-md bg-[var(--primary)] px-2.5 py-1 text-[12px] font-medium text-[var(--primary-foreground)] hover:bg-[var(--primary-hover)] disabled:cursor-not-allowed disabled:opacity-40"
            >
              {totalQuestions > 1 ? t("Submit answers") : t("Submit")}
            </button>
          )}
        </div>
      </div>
    </div>
  );
});
InteractiveAskUserCard.displayName = "InteractiveAskUserCard";

/**
 * One question: its prompt, its options, the free-text row and Skip.
 *
 * Options are rows, not boxes. Nesting a bordered control per option inside a
 * bordered card reads as a form to fill in; a numbered row that lights up
 * under the cursor reads as a list to pick from — the rule the mastery card
 * already set for itself (see ``MasteryQuestionCard``). The number is not
 * decoration: it is the key that picks that row.
 */
const QuestionBody = memo(function QuestionBody({
  question,
  pickedLabels,
  customDraft,
  customSelected,
  locked,
  spaced,
  onPickOption,
  onSelectCustom,
  onCustomTextChange,
}: {
  question: AskUserQuestion;
  pickedLabels: string[];
  customDraft: string;
  customSelected: boolean;
  locked: boolean;
  /** Something is rendered above (intro, status, tabs) and needs clearing. */
  spaced: boolean;
  onPickOption: (label: string) => void;
  onSelectCustom: () => void;
  onCustomTextChange: (text: string) => void;
}) {
  const { t } = useTranslation();
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (customSelected) {
      textareaRef.current?.focus();
    }
  }, [customSelected]);

  return (
    <>
      <div
        className={
          (spaced ? "mt-1.5 " : "") +
          "whitespace-pre-line text-[15px] font-medium leading-snug text-[var(--foreground)]"
        }
      >
        <InlineMarkdown content={question.prompt} />
        {question.multi_select ? (
          <span className="ml-1.5 text-[11px] font-normal text-[var(--muted-foreground)]">
            {t("Select all that apply.")}
          </span>
        ) : null}
      </div>

      {question.options.length > 0 ? (
        <div className="mt-1.5 flex flex-col">
          {question.options.map((option, idx) => {
            const isPicked = question.multi_select
              ? pickedLabels.includes(option.label)
              : !customSelected && pickedLabels[0] === option.label;
            return (
              <button
                key={`${idx}-${option.label}`}
                type="button"
                onClick={() => !locked && onPickOption(option.label)}
                disabled={locked}
                aria-pressed={isPicked}
                className={
                  "group -mx-1.5 flex w-[calc(100%+0.75rem)] items-start gap-2.5 rounded-lg px-1.5 py-1 text-left transition-colors " +
                  (isPicked
                    ? "bg-[color-mix(in_srgb,var(--foreground)_6%,transparent)]"
                    : locked
                      ? ""
                      : "hover:bg-[color-mix(in_srgb,var(--foreground)_3.5%,transparent)]") +
                  " disabled:cursor-not-allowed disabled:opacity-60"
                }
              >
                <span
                  className={
                    "flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-[12px] font-semibold tabular-nums transition-colors " +
                    (isPicked
                      ? "bg-[var(--primary)] text-[var(--primary-foreground)]"
                      : "bg-[color-mix(in_srgb,var(--foreground)_6%,transparent)] text-[var(--muted-foreground)] group-hover:text-[var(--foreground)]")
                  }
                >
                  {question.multi_select && isPicked ? "✓" : idx + 1}
                </span>
                <span className="min-w-0 flex-1 pt-0.5">
                  <span className="block text-[14px] font-medium leading-snug text-[var(--foreground)]">
                    <InlineMarkdown content={option.label} />
                  </span>
                  {option.description ? (
                    <span className="mt-0.5 block text-[12.5px] leading-snug text-[var(--muted-foreground)]">
                      <InlineMarkdown content={option.description} />
                    </span>
                  ) : null}
                </span>
              </button>
            );
          })}
        </div>
      ) : null}

      {/* Saying it yourself is one more way to answer, so it reads as the last
          row of the list — same badge slot, same hover — instead of sitting in
          a band of its own behind a second rule. */}
      {question.allow_free_text ? (
        <div className={question.options.length > 0 ? "" : "mt-1.5"}>
          {customSelected ? (
            <div className="flex min-w-0 items-start gap-2.5 px-0 py-1">
              <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-[var(--primary)] text-[var(--primary-foreground)]">
                <Pencil size={13} strokeWidth={2} />
              </span>
              <textarea
                ref={textareaRef}
                value={customDraft}
                onChange={(event) => onCustomTextChange(event.target.value)}
                placeholder={question.placeholder ?? t("Type your reply…")}
                rows={2}
                disabled={locked}
                className="min-h-[1.5rem] w-full resize-y bg-transparent pt-0.5 text-[14px] leading-snug text-[var(--foreground)] outline-hidden placeholder:text-[var(--muted-foreground)] disabled:opacity-60"
              />
            </div>
          ) : (
            <button
              type="button"
              onClick={() => !locked && onSelectCustom()}
              disabled={locked}
              className="group -mx-1.5 flex w-[calc(100%+0.75rem)] items-center gap-2.5 rounded-lg px-1.5 py-1 text-left transition-colors hover:bg-[color-mix(in_srgb,var(--foreground)_3.5%,transparent)] disabled:cursor-not-allowed disabled:opacity-60"
            >
              <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-[color-mix(in_srgb,var(--foreground)_6%,transparent)] text-[var(--muted-foreground)] group-hover:text-[var(--foreground)]">
                <Pencil size={13} strokeWidth={2} />
              </span>
              <span className="truncate text-[14px] text-[var(--muted-foreground)] group-hover:text-[var(--foreground)]">
                {customDraft.trim()
                  ? t("Other: {{text}}", { text: customDraft.trim() })
                  : t("Something else…")}
              </span>
            </button>
          )}
        </div>
      ) : null}
    </>
  );
});
QuestionBody.displayName = "QuestionBody";

// ---------- resolved (read-only) mode ----------

const ResolvedAskUserCard = memo(function ResolvedAskUserCard({
  payload,
  answers,
  collapsible,
  defaultCollapsed,
}: {
  payload: AskUserPayload;
  answers: AskUserAnswer[];
  collapsible: boolean;
  defaultCollapsed: boolean;
}) {
  const { t } = useTranslation();
  // Null means "follow defaultCollapsed"; once the user toggles, their
  // explicit choice wins across research-progress re-renders.
  const [manualCollapsed, setManualCollapsed] = useState<boolean | null>(null);
  const collapsed = collapsible ? (manualCollapsed ?? defaultCollapsed) : false;

  const toggleCollapsed = useCallback(() => {
    setManualCollapsed((current) => !(current ?? defaultCollapsed));
  }, [defaultCollapsed]);

  const byId = useMemo(() => {
    const map = new Map<string, string>();
    for (const a of answers) map.set(a.questionId, a.text);
    return map;
  }, [answers]);

  const answeredCount = useMemo(() => {
    let n = 0;
    for (const q of payload.questions) {
      if ((byId.get(q.id) ?? "").trim().length > 0) n += 1;
    }
    return n;
  }, [payload.questions, byId]);

  // Same shell as the question it replaces (see ``AskUserOptions``): the
  // prompt drops to muted, the answer holds the foreground, and nothing else
  // is added — an answered exchange is history, not a panel. ``collapsible``
  // is research's alone: it needs the bubble back for the outline editor, so
  // there the card keeps a header row to fold from.
  return (
    <div
      data-testid="ask-user-answers"
      className="mt-3 rounded-xl border border-[var(--border)] bg-[var(--card)] px-3.5 py-2.5 shadow-[0_1px_2px_rgba(0,0,0,0.04),0_4px_14px_rgba(0,0,0,0.04)]"
    >
      {collapsible ? (
        <button
          type="button"
          onClick={toggleCollapsed}
          aria-expanded={!collapsed}
          className={`-mx-1.5 flex w-[calc(100%+0.75rem)] items-center gap-1.5 rounded-lg px-1.5 py-1 text-left transition-colors hover:bg-[color-mix(in_srgb,var(--foreground)_3.5%,transparent)] ${
            collapsed ? "" : "mb-2"
          }`}
        >
          <ChevronDown
            size={12}
            className={`shrink-0 text-[var(--muted-foreground)] transition-transform ${
              collapsed ? "-rotate-90" : ""
            }`}
          />
          <span className="text-[12.5px] font-medium text-[var(--muted-foreground)]">
            {t("Your answers")}
          </span>
          {collapsed && (
            <span className="text-[11px] text-[var(--muted-foreground)]">
              · {answeredCount}/{payload.questions.length} {t("answered")}
            </span>
          )}
        </button>
      ) : null}
      {!collapsed && (
        <div className="space-y-2">
          {payload.questions.map((q) => {
            const value = (byId.get(q.id) ?? "").trim();
            return (
              <div key={q.id} className="space-y-0.5">
                <div className="whitespace-pre-line text-[12.5px] leading-snug text-[var(--muted-foreground)]">
                  <InlineMarkdown content={q.prompt} />
                </div>
                <div className="text-[14px] font-medium leading-snug text-[var(--foreground)]">
                  {value ? (
                    <InlineMarkdown content={value} />
                  ) : (
                    <span className="font-normal italic text-[var(--muted-foreground)]">
                      {t("(skipped)")}
                    </span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
});
ResolvedAskUserCard.displayName = "ResolvedAskUserCard";
