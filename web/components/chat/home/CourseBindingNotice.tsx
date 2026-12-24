"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { memo, useEffect, useRef, useState, type ReactNode } from "react";
import { BookMarked, Loader2, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  createCourse,
  declineCourse,
  dismissCourseProposal,
  putCourseBinding,
  type Course,
  type Proposal,
} from "@/lib/course-api";

import {
  CourseCreateForm,
  DisciplineFields,
  courseErrorMessage,
  useAdoptCoursePath,
} from "./CourseCreateForm";
import { CoursePickerDialog } from "./CoursePickerDialog";

/**
 * Proposals the learner settled in this tab, kept across remounts: a card the
 * learner closed or declined must not come back while they stay in the
 * conversation, even before the server's record is re-read.
 * The other open cards a decline settles server-side drop out once the
 * course view is re-read (their status is no longer `open`).
 */
const settled = new Set<string>();

const settledKey = (sessionId: string, proposalId: string) =>
  `${sessionId}\u0000${proposalId}`;

function isHidden(sessionId: string, proposal: Proposal): boolean {
  return settled.has(settledKey(sessionId, proposal.proposal_id));
}

const CHIP =
  "inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[11.5px] font-medium transition disabled:cursor-not-allowed disabled:opacity-50";
const PRIMARY = `${CHIP} bg-[var(--primary)] text-[var(--primary-foreground)] hover:bg-[var(--primary-hover)]`;
const QUIET = `${CHIP} text-[var(--muted-foreground)] hover:bg-[var(--accent)] hover:text-[var(--foreground)]`;

function CardFrame({
  children,
  onClose,
  closeDisabled,
  compact = false,
}: {
  children: ReactNode;
  onClose?: () => void;
  closeDisabled?: boolean;
  compact?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <div
      data-course-proposal
      className={`mt-3 flex items-start gap-3 rounded-2xl border border-[var(--border)] bg-[var(--card)] ${
        compact ? "px-3.5 py-2.5" : "p-4"
      } shadow-[0_1px_2px_rgba(0,0,0,0.04)]`}
    >
      <BookMarked
        className="mt-0.5 h-4 w-4 shrink-0 text-[var(--primary)]"
        strokeWidth={1.7}
        aria-hidden
      />
      <div className="min-w-0 flex-1">{children}</div>
      {onClose ? (
        <button
          type="button"
          onClick={onClose}
          disabled={closeDisabled}
          aria-label={t("Close")}
          className="rounded-lg p-1 text-[var(--muted-foreground)] hover:bg-[var(--accent)] disabled:cursor-not-allowed disabled:opacity-40"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      ) : null}
    </div>
  );
}

function percent(p: number | null | undefined): string {
  return typeof p === "number" && Number.isFinite(p) ? `${Math.round(p * 100)}%` : "";
}

/**
 * One course proposal, by kind. Every action is a REST call; a
 * change of course moves the conversation to the course's path page.
 * `disabled` is set by the parent while a turn streams: the
 * backend refuses every binding change then (`409 turn_running`).
 */
export const CourseBindingNotice = memo(function CourseBindingNotice({
  proposal,
  sessionId,
  disabled = false,
}: {
  proposal: Proposal;
  sessionId: string;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const redirect = useAdoptCoursePath();
  const [hidden, setHidden] = useState(() => isHidden(sessionId, proposal));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(proposal.kind === "create");
  const [pickerOpen, setPickerOpen] = useState(false);
  const [upgradeName, setUpgradeName] = useState(proposal.suggested_name);
  const [upgradeDiscipline, setUpgradeDiscipline] = useState("");
  const [upgradeSub, setUpgradeSub] = useState("");
  const [upgradeExisting, setUpgradeExisting] = useState<Course | null>(null);
  const upgradeNameEdited = useRef(false);

  // A late name suggestion (SESSION_META tm_course_proposal_update) fills the
  // upgrade name only while the learner has not typed one (as the create form).
  const lateName = proposal.suggested_name;
  useEffect(() => {
    if (!lateName || upgradeNameEdited.current) return;
    setUpgradeName((current) => current || lateName);
  }, [lateName]);

  const locked = disabled || busy;
  if (hidden || proposal.status !== "open" || isHidden(sessionId, proposal)) {
    return null;
  }

  const settle = () => {
    settled.add(settledKey(sessionId, proposal.proposal_id));
    setHidden(true);
  };

  const run = async (action: () => Promise<void>) => {
    if (locked) return;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (reason) {
      setError(courseErrorMessage(t, reason));
    } finally {
      setBusy(false);
    }
  };

  const dismiss = () =>
    run(async () => {
      await dismissCourseProposal(sessionId, proposal.proposal_id);
      settle();
    });

  const decline = () =>
    run(async () => {
      await declineCourse(sessionId, { proposal_id: proposal.proposal_id });
      settle();
    });

  const bind = (courseId: string, mode: "resolve" | "switch") =>
    run(async () => {
      await putCourseBinding(sessionId, {
        course_id: courseId,
        mode,
        proposal_id: proposal.proposal_id,
      });
      settle();
      await redirect(sessionId);
    });

  const upgrade = () =>
    run(async () => {
      setUpgradeExisting(null);
      try {
        const result = await createCourse({
          discipline: upgradeDiscipline,
          ...(upgradeDiscipline === "medical" && upgradeSub
            ? { discipline_sub: upgradeSub }
            : {}),
          canonical_name: upgradeName.trim(),
          adopt_path_id: proposal.legacy_path_id,
          session_id: sessionId,
          proposal_id: proposal.proposal_id,
        });
        settle();
        await redirect(sessionId, result.course);
      } catch (reason) {
        // 409 course_exists: the name is taken — offer that course instead.
        const existing =
          reason && typeof reason === "object" && "existing" in reason
            ? ((reason as { existing?: Course }).existing ?? null)
            : null;
        if (existing) setUpgradeExisting(existing);
        throw reason;
      }
    });

  const joinExisting = (course: Course) =>
    run(async () => {
      await putCourseBinding(sessionId, {
        course_id: course.course_id,
        mode: "resolve",
        proposal_id: proposal.proposal_id,
      });
      settle();
      await redirect(sessionId, course);
    });

  const errorLine = error ? (
    <p role="alert" className="mt-2 text-[11.5px] text-red-600 dark:text-red-400">
      {error}
    </p>
  ) : null;

  switch (proposal.kind) {
    case "attach_notice": {
      const name = proposal.current?.canonical_name ?? "";
      return (
        <CardFrame compact onClose={() => void dismiss()} closeDisabled={locked}>
          <button
            type="button"
            disabled={locked}
            onClick={() => setPickerOpen(true)}
            className="text-left text-[12.5px] text-[var(--muted-foreground)] hover:text-[var(--foreground)] disabled:cursor-not-allowed"
          >
            {t("Filed under “{{name}}” · change", { name })}
          </button>
          {errorLine}
          <CoursePickerDialog
            open={pickerOpen}
            sessionId={sessionId}
            bindingState="bound"
            proposalId={proposal.proposal_id}
            disabled={disabled}
            onClose={() => setPickerOpen(false)}
            onChanged={settle}
          />
        </CardFrame>
      );
    }
    case "candidates": {
      const candidates = proposal.candidates.slice(0, 3);
      return (
        <CardFrame onClose={() => void dismiss()} closeDisabled={locked}>
          <div className="text-[13px] font-medium text-[var(--foreground)]">
            {t("Which course does this conversation belong to?")}
          </div>
          {proposal.fallback ? (
            <p className="mt-0.5 text-[11px] text-[var(--muted-foreground)]">
              {t("A rough guess: the match was not confident.")}
            </p>
          ) : null}
          <div className="mt-3 flex flex-wrap items-center gap-2">
            {candidates.map((candidate) => (
              <button
                key={candidate.course_id}
                type="button"
                disabled={locked}
                onClick={() => void bind(candidate.course_id, "resolve")}
                className={`${CHIP} border border-[var(--border)] text-[var(--foreground)] hover:bg-[var(--accent)]`}
              >
                <span>{candidate.canonical_name}</span>
                {percent(candidate.p) ? (
                  <span className="text-[10.5px] tabular-nums text-[var(--muted-foreground)]">
                    {percent(candidate.p)}
                  </span>
                ) : null}
              </button>
            ))}
            <button
              type="button"
              disabled={locked}
              onClick={() => setCreating(true)}
              className={QUIET}
            >
              {t("None of these / new course")}
            </button>
            <button
              type="button"
              disabled={locked}
              onClick={() => void decline()}
              className={QUIET}
            >
              {t("Leave without a course")}
            </button>
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--muted-foreground)]" />}
          </div>
          {creating ? (
            <div className="mt-3 border-t border-[var(--border)] pt-3">
              <CourseCreateForm
                sessionId={sessionId}
                proposalId={proposal.proposal_id}
                suggestedName={proposal.suggested_name}
                suggestedDiscipline={proposal.suggested_discipline}
                disabled={locked}
                onDone={settle}
              />
            </div>
          ) : null}
          {errorLine}
        </CardFrame>
      );
    }
    case "create":
      return (
        <CardFrame onClose={() => void dismiss()} closeDisabled={locked}>
          <div className="text-[13px] font-medium text-[var(--foreground)]">
            {t("Suggested: a new course")}
          </div>
          <p className="mt-0.5 text-[11px] text-[var(--muted-foreground)]">
            {t("None of your courses matches this conversation. Name the course; you can change it later.")}
          </p>
          <div className="mt-3">
            <CourseCreateForm
              sessionId={sessionId}
              proposalId={proposal.proposal_id}
              suggestedName={proposal.suggested_name}
              suggestedDiscipline={proposal.suggested_discipline}
              disabled={locked}
              onDone={settle}
            />
          </div>
          <div className="mt-2 flex flex-wrap gap-2">
            <button
              type="button"
              disabled={locked}
              onClick={() => setPickerOpen(true)}
              className={QUIET}
            >
              {t("Choose one of my courses")}
            </button>
            <button
              type="button"
              disabled={locked}
              onClick={() => void decline()}
              className={QUIET}
            >
              {t("Leave without a course")}
            </button>
          </div>
          {errorLine}
          <CoursePickerDialog
            open={pickerOpen}
            sessionId={sessionId}
            bindingState="pending"
            proposalId={proposal.proposal_id}
            disabled={disabled}
            onClose={() => setPickerOpen(false)}
            onChanged={settle}
          />
        </CardFrame>
      );
    case "shift": {
      const target = proposal.candidates[0];
      if (!target) return null;
      return (
        <CardFrame compact>
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[12.5px] text-[var(--foreground)]">
              {t("This question seems to belong to “{{name}}”. Switch?", {
                name: target.canonical_name,
              })}
            </span>
            <button
              type="button"
              disabled={locked}
              onClick={() => void bind(target.course_id, "switch")}
              className={PRIMARY}
            >
              {t("Switch")}
            </button>
            <button
              type="button"
              disabled={locked}
              onClick={() => void dismiss()}
              className={QUIET}
            >
              {t("Ignore")}
            </button>
          </div>
          {errorLine}
        </CardFrame>
      );
    }
    case "upgrade": {
      const ready = Boolean(upgradeName.trim() && upgradeDiscipline);
      return (
        <CardFrame onClose={() => void dismiss()} closeDisabled={locked}>
          <div className="text-[13px] font-medium text-[var(--foreground)]">
            {t("Turn this learning path into the course “{{name}}”?", {
              name: upgradeName.trim() || proposal.suggested_name,
            })}
          </div>
          <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-end">
            <label className="block min-w-0 flex-[2]">
              <span className="text-[10.5px] text-[var(--muted-foreground)]">
                {t("Course name")}
              </span>
              <input
                value={upgradeName}
                disabled={locked}
                maxLength={80}
                onChange={(event) => {
                  upgradeNameEdited.current = true;
                  setUpgradeName(event.target.value);
                  setUpgradeExisting(null);
                }}
                className="mt-1 h-9 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-2.5 text-[12.5px] outline-hidden focus:border-[var(--ring)] disabled:opacity-50"
              />
            </label>
            <DisciplineFields
              discipline={upgradeDiscipline}
              disciplineSub={upgradeSub}
              disabled={locked}
              onDiscipline={(value) => {
                setUpgradeDiscipline(value);
                setUpgradeSub("");
              }}
              onDisciplineSub={setUpgradeSub}
            />
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={locked || !ready}
              onClick={() => void upgrade()}
              className={PRIMARY}
            >
              {busy && <Loader2 className="h-3 w-3 animate-spin" />}
              {t("Make it a course")}
            </button>
            <button
              type="button"
              disabled={locked}
              onClick={() => void dismiss()}
              className={QUIET}
            >
              {t("Not now")}
            </button>
          </div>
          {upgradeExisting ? (
            <div className="mt-2 flex flex-wrap items-center gap-2 text-[11.5px] text-[var(--muted-foreground)]">
              <span>
                {t("“{{name}}” is already one of your courses.", {
                  name: upgradeExisting.canonical_name,
                })}
              </span>
              <button
                type="button"
                disabled={locked}
                onClick={() => void joinExisting(upgradeExisting)}
                className={PRIMARY}
              >
                {t("File under the existing course")}
              </button>
            </div>
          ) : null}
          {errorLine}
        </CardFrame>
      );
    }
    default:
      return null;
  }
});

/** The cards a message owns, already reduced to their current state. */
export function CourseBindingNotices({
  proposals,
  sessionId,
  disabled,
}: {
  proposals: Proposal[];
  sessionId: string;
  disabled?: boolean;
}) {
  return (
    <>
      {proposals.map((proposal) => (
        <CourseBindingNotice
          key={proposal.proposal_id}
          proposal={proposal}
          sessionId={sessionId}
          disabled={disabled}
        />
      ))}
    </>
  );
}
