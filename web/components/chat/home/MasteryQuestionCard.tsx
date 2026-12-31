// Modified by the Gradus project, 2026.
"use client";

/** Historical question cards display the saved prompt, answer and assessment. */
import { memo } from "react";
import { useTranslation } from "react-i18next";
import { LearningText } from "@/components/common/LearningText";
import InlineMarkdown from "@/components/common/InlineMarkdown";
import type { MasteryGradeResult, MasteryQuestion } from "@/lib/mastery-question";

const DIFFICULTY_LABELS: Record<string, string> = {
  easy: "Easy", medium: "Medium", hard: "Hard",
};

type OptionState = "idle" | "picked" | "correct" | "wrong";

function OptionRow({
  option,
  index,
  state,
}: {
  option: { label: string; body: string };
  index: number;
  state: OptionState;
}) {
  const letter = option.label || String.fromCharCode(65 + index);
  // The marker carries the state on its own: outline → filled, in whatever
  // colour the verdict gives it. The row never becomes a coloured block.
  const marker =
    state === "correct" || state === "picked"
      ? "border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)]"
      : state === "wrong"
        ? "border-[var(--destructive)] bg-[var(--destructive)] text-[var(--destructive-foreground)]"
        : "border-[var(--border)] text-[var(--muted-foreground)] group-hover:border-[color-mix(in_srgb,var(--foreground)_35%,transparent)] group-hover:text-[var(--foreground)]";
  const body =
    state === "wrong"
      ? "text-[var(--muted-foreground)]"
      : "text-[var(--foreground)]";
  return (
    <div className="-mx-2 flex items-baseline gap-3 rounded-lg px-2 py-1.5 text-left">
      <span
        className={
          "relative top-px flex h-[19px] w-[19px] shrink-0 items-center justify-center rounded-full border text-[10.5px] font-semibold transition-colors " +
          marker
        }
      >
        {letter}
      </span>
      {/* The body is the option. It is never printed beside its own letter. */}
      <span className={"min-w-0 flex-1 text-[13.5px] leading-relaxed " + body}>
        <LearningText size={13.5}><InlineMarkdown content={option.body} /></LearningText>
      </span>
    </div>
  );
}

interface MasteryQuestionCardProps {
  question: MasteryQuestion;
  grade: MasteryGradeResult | null;
  skipped?: boolean;
  submittedAnswer: string;
  submittedAnswers?: ReadonlyMap<string, string>;
}

const SingleMasteryQuestionCard = memo(function SingleMasteryQuestionCard({
  question, grade, skipped, submittedAnswer,
}: MasteryQuestionCardProps) {
  const { t } = useTranslation();
  const learnerAnswer = grade?.learnerAnswer || submittedAnswer;
  const hasChoices = question.options.length > 0;
  const ungraded = grade?.result === "ungraded";
  const difficultyLabel = DIFFICULTY_LABELS[question.difficulty] ?? "";
  const meta = [
    question.objectiveName,
    difficultyLabel ? t(difficultyLabel) : "",
    question.attempt > 1
      ? t("Attempt {{count}}", { count: question.attempt })
      : "",
  ].filter(Boolean);

  // The rule down the left margin is the whole status indicator.
  const rule = ungraded ? "border-dashed border-[var(--border)]" : grade
    ? grade.isCorrect
      ? "border-[var(--primary)]"
      : "border-[var(--destructive)]"
    : skipped
      ? // Closed, but nothing was judged — a dashed rule says "set aside"
        // where a solid one would claim a verdict that was never made.
        "border-dashed border-[var(--border)]"
      : "border-[var(--border)]";

  const optionState = (option: { label: string }): OptionState => {
    if (ungraded) return "idle";
    if (grade?.correctLabel && option.label === grade.correctLabel) return "correct";
    if (option.label === learnerAnswer) return grade && !grade.isCorrect ? "wrong" : "picked";
    return "idle";
  };

  return (
    <div
      className={"my-4 border-l-2 pl-4 transition-colors sm:pl-5 " + rule}
    >
      {meta.length > 0 ? (
        <div className="text-[11px] leading-5 text-[var(--muted-foreground)]">
          {meta.join(" · ")}
        </div>
      ) : null}

      <div className="mt-0.5 font-sans text-[15.5px] font-semibold leading-relaxed tracking-[-0.01em] text-[var(--foreground)]">
        <LearningText size={15.5}><InlineMarkdown content={question.prompt} /></LearningText>
      </div>
      {hasChoices ? (
        <div className="mt-2.5 flex flex-col gap-0.5">
          {question.options.map((option, idx) => (
            <OptionRow
              key={`${option.label}-${idx}`}
              option={option}
              index={idx}
              state={optionState(option)}
            />
          ))}
        </div>
      ) : null}

      {learnerAnswer && <div className="mt-2 text-[12.5px] text-[var(--muted-foreground)]"><LearningText size={12.5}><InlineMarkdown content={learnerAnswer} /></LearningText></div>}

      {/* The ruling, as prose under a hairline — not another coloured panel. */}
      {grade ? (
        <div className="mt-3 border-t border-[var(--border)] pt-2.5">
          <div className="text-[12.5px] leading-relaxed">
            <span
              className={
                "font-semibold " +
                (ungraded ? "text-[var(--muted-foreground)]" : grade.isCorrect
                  ? "text-[var(--primary)]"
                  : "text-[var(--destructive)]")
              }
            >
              {ungraded ? t("Ungraded — mastery unchanged") : grade.result === "partial" ? t("Partially correct") : grade.isCorrect ? t("Correct") : t("Not quite")}
            </span>
            {!ungraded && !grade.isCorrect && grade.correctLabel ? (
              <span className="text-[var(--foreground)]">
                {" · "}
                <LearningText inline size={12.5}>{t("Answer: {{label}}", { label: grade.correctLabel })}</LearningText>
              </span>
            ) : null}
          </div>
          {grade.explanation ? (
            <div className="mt-1 text-[12.5px] leading-relaxed text-[var(--muted-foreground)]">
              <LearningText size={12.5}><InlineMarkdown content={grade.explanation} /></LearningText>
            </div>
          ) : null}
          {grade.feedback && grade.feedback !== grade.explanation && <div className="mt-1 text-[12.5px]"><LearningText size={12.5}><InlineMarkdown content={grade.feedback} /></LearningText></div>}
        </div>
      ) : null}

      {skipped && <div className="mt-2.5 text-[11px] text-[var(--muted-foreground)]">{t("Skipped — no attempt was recorded for this question.")}</div>}
    </div>
  );
});

export const MasteryQuestionCard = memo(function MasteryQuestionCard(props: MasteryQuestionCardProps) {
  if (props.question.questionType !== "group") return <SingleMasteryQuestionCard {...props} />;
  return <section className="my-4" aria-label={props.question.prompt}>
    {props.question.prompt && <div className="font-sans font-semibold"><LearningText size={16}><InlineMarkdown content={props.question.prompt} /></LearningText></div>}
    {props.question.questions?.map((part) => {
      const grade = props.grade?.results?.find((result) => result.questionId === part.questionId) ?? null;
      return <SingleMasteryQuestionCard key={part.questionId} question={part} grade={grade}
        skipped={props.skipped} submittedAnswer={grade?.learnerAnswer || props.submittedAnswers?.get(part.questionId) || ""} />;
    })}
  </section>;
});

export default MasteryQuestionCard;
