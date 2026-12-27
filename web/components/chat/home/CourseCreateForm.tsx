"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Loader2, Sparkles } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAcademicMetadata } from "@/hooks/useAcademicMetadata";

import { useOptionalChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import { MASTERY_WORKSPACE_MODE } from "@/core/turn/workspace-mode";
import {
  createCourse,
  getCourseSession,
  lookupCourse,
  putCourseBinding,
  suggestCourseName,
  type Course,
} from "@/lib/course-api";
import { bindingModeFor, courseAdoptedPath } from "@/lib/course-binding";

type Translate = ReturnType<typeof useTranslation>["t"];

/**
 * The learner-facing sentence for a rejected course request: by the backend's
 * `detail.code` first, then by HTTP status. The backend's own `message` (and a
 * synthetic `http_<status>` code) is never shown — it is English developer
 * text, and a 422's pydantic detail is an array of field errors.
 */
export function courseErrorMessage(t: Translate, error: unknown): string {
  const record =
    error && typeof error === "object" ? (error as Record<string, unknown>) : {};
  const code = typeof record.code === "string" ? record.code : "";
  const status = typeof record.status === "number" ? record.status : null;
  switch (code) {
    case "turn_running":
      return t("The tutor is still answering. Try again when the turn ends.");
    case "path_already_linked":
      return t("This learning path already belongs to a course.");
    case "path_not_found":
      return t("This learning path no longer exists.");
    case "course_exists":
      return t("A course with this name already exists.");
    case "revision_conflict":
      return t("The course changed in the meantime. Reload and try again.");
    case "mode_not_applicable":
      return t("This conversation's course changed in the meantime. Reload and try again.");
    case "course_not_found":
      return t("This course no longer exists.");
    case "proposal_not_found":
    case "session_not_found":
      return t("This suggestion is no longer available. Reload and try again.");
    case "invalid_course_input":
      return t("Check the course name and discipline.");
    case "suggestion_unavailable":
      return t("This is not available right now. Try again later.");
    case "network_error":
      return t("The server could not be reached. Check your connection and try again.");
    default:
      break;
  }
  switch (status) {
    case 0:
      return t("The server could not be reached. Check your connection and try again.");
    case 404:
      return t("This suggestion is no longer available. Reload and try again.");
    case 409:
      return t("The course changed in the meantime. Reload and try again.");
    case 422:
      return t("Check the course name and discipline.");
    case 503:
      return t("This is not available right now. Try again later.");
    default:
      return t("The course could not be changed.");
  }
}

const FIELD_CLASS =
  "h-9 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-2.5 text-[12.5px] text-[var(--foreground)] outline-hidden transition-colors focus:border-[var(--ring)] disabled:opacity-50";

/** The discipline select (and the medical sub-discipline select). */
export function DisciplineFields({
  discipline,
  disciplineSub,
  disabled,
  creationOnly = false,
  onDiscipline,
  onDisciplineSub,
}: {
  discipline: string;
  disciplineSub: string;
  disabled?: boolean;
  creationOnly?: boolean;
  onDiscipline: (value: string) => void;
  onDisciplineSub: (value: string) => void;
}) {
  const { t } = useTranslation();
  const { data, failed, retry } = useAcademicMetadata();
  const subjects = creationOnly
    ? (data?.create_subjects.flatMap((value) =>
        data.subjects.filter((subject) => subject.value === value),
      ) ?? [])
    : (data?.subjects ?? []);
  const subDisciplines =
    data?.subjects.find((subject) => subject.value === discipline)?.sub_disciplines ?? [];
  return (
    <>
      <label className="block min-w-0 flex-1">
        <span className="text-[10.5px] text-[var(--muted-foreground)]">
          {t("Discipline")}
        </span>
        <select
          value={discipline}
          disabled={disabled || !data}
          onChange={(event) => onDiscipline(event.target.value)}
          className={`mt-1 ${FIELD_CLASS}`}
        >
          <option value="">
            {t(data ? "Choose a discipline" : failed ? "shell.learning.loadFailed" : "Loading…")}
          </option>
          {!data && discipline && <option value={discipline}>{discipline}</option>}
          {subjects.map(({ value, label }) => (
            <option key={value} value={value}>
              {t(label)}
            </option>
          ))}
        </select>
      </label>
      {subDisciplines.length > 0 && (
        <label className="block min-w-0 flex-1">
          <span className="text-[10.5px] text-[var(--muted-foreground)]">
            {t("Field of medicine")}
          </span>
          <select
            value={disciplineSub}
            disabled={disabled}
            onChange={(event) => onDisciplineSub(event.target.value)}
            className={`mt-1 ${FIELD_CLASS}`}
          >
            <option value="">{t("Not specified")}</option>
            {subDisciplines.map(({ value, label }) => (
              <option key={value} value={value}>
                {t(label)}
              </option>
            ))}
          </select>
        </label>
      )}
      {failed && (
        <button type="button" className="tm-link-button" onClick={retry} disabled={disabled}>
          {t("shell.retry")}
        </button>
      )}
    </>
  );
}

/**
 * After a REST binding change a learning conversation takes its course's path,
 * in place: learning is a mode of the one chat page. `PUT`
 * answers with the binding only, so the path is read back from
 * `GET /api/courses/sessions/{sid}`; a create's own course is the fallback
 * when that read fails. An ordinary chat keeps its mode and sends no path.
 */
export function useAdoptCoursePath() {
  // The course cards and picker can render outside a chat page (none to adopt).
  const chat = useOptionalChatStateAdapter();
  const selected = chat?.state.sessionId ?? null;
  const learning = chat?.state.workspaceMode === MASTERY_WORKSPACE_MODE;
  const setMasteryPathId = chat?.setMasteryPathId;
  return useCallback(
    async (sessionId: string, fallback?: Pick<Course, "path_id"> | null) => {
      let pathId: string | null = null;
      try {
        const view = await getCourseSession(sessionId);
        pathId = courseAdoptedPath({
          status: view.binding?.state ?? (view.course ? "bound" : null),
          course: view.course,
          sessionId,
          turnRunning: false,
        });
      } catch {
        pathId = courseAdoptedPath({
          status: fallback ? "bound" : null,
          course: fallback,
          sessionId,
          turnRunning: false,
        });
      }
      if (pathId && learning && selected === sessionId) setMasteryPathId?.(pathId);
      return pathId;
    },
    [learning, selected, setMasteryPathId],
  );
}

type Collision = { course: Course; exact: boolean };

/**
 * The create flow: edit the name and discipline, look the name up
 * first, then create the course and file this conversation under it.
 *
 * A lookup hit (exact or alias) can only be joined — creating it again would
 * be refused as `course_exists`. Similar names are offered alongside "create
 * anyway". A name the AI suggests later fills an empty field but never
 * replaces what the learner typed.
 */
export function CourseCreateForm({
  sessionId,
  proposalId,
  bindingState = "pending",
  suggestedName = "",
  suggestedDiscipline = "",
  disabled = false,
  submitLabel,
  onDone,
  onBusyChange,
}: {
  sessionId: string;
  proposalId?: string;
  /** The conversation's binding: a bound one is corrected, any other resolved. */
  bindingState?: "none" | "pending" | "declined" | "bound";
  suggestedName?: string;
  suggestedDiscipline?: string;
  disabled?: boolean;
  submitLabel?: string;
  /** Called once the conversation belongs to a course. */
  onDone?: () => void;
  /** Reports a request in flight (the picker must not close meanwhile). */
  onBusyChange?: (busy: boolean) => void;
}) {
  const { t } = useTranslation();
  const redirect = useAdoptCoursePath();
  const [name, setName] = useState(suggestedName);
  const [discipline, setDiscipline] = useState(suggestedDiscipline);
  const [disciplineSub, setDisciplineSub] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [collision, setCollision] = useState<Collision | null>(null);
  const [similar, setSimilar] = useState<Course[]>([]);
  const nameEdited = useRef(false);

  // A late suggestion (SESSION_META tm_course_proposal_update) fills the name
  // only while the learner has not typed one.
  useEffect(() => {
    if (!suggestedName || nameEdited.current) return;
    setName((current) => current || suggestedName);
  }, [suggestedName]);
  useEffect(() => {
    if (!suggestedDiscipline) return;
    setDiscipline((current) => current || suggestedDiscipline);
  }, [suggestedDiscipline]);

  useEffect(() => {
    onBusyChange?.(busy);
  }, [busy, onBusyChange]);

  const locked = disabled || busy;
  const trimmed = name.trim();
  const bound = bindingState === "bound";

  const finish = useCallback(
    async (fallback?: Pick<Course, "path_id"> | null) => {
      await redirect(sessionId, fallback);
      onDone?.();
    },
    [onDone, redirect, sessionId],
  );

  const join = async (course: Course) => {
    if (locked) return;
    setBusy(true);
    setError(null);
    try {
      await putCourseBinding(sessionId, {
        course_id: course.course_id,
        mode: bindingModeFor(bindingState),
        ...(proposalId ? { proposal_id: proposalId } : {}),
      });
      await finish(course);
    } catch (reason) {
      setError(courseErrorMessage(t, reason));
    } finally {
      setBusy(false);
    }
  };

  const create = async () => {
    try {
      // A bound conversation cannot be resolved into the new course (the
      // backend answers mode_not_applicable): create it unattached, then
      // correct the binding onto it.
      const result = await createCourse({
        discipline,
        ...(discipline === "medical" && disciplineSub
          ? { discipline_sub: disciplineSub }
          : {}),
        canonical_name: trimmed,
        ...(bound
          ? {}
          : { session_id: sessionId, ...(proposalId ? { proposal_id: proposalId } : {}) }),
      });
      if (bound) {
        await putCourseBinding(sessionId, {
          course_id: result.course.course_id,
          mode: "correct",
          ...(proposalId ? { proposal_id: proposalId } : {}),
        });
      }
      await finish(result.course);
    } catch (reason) {
      const existing =
        reason && typeof reason === "object" && "existing" in reason
          ? ((reason as { existing?: Course }).existing ?? null)
          : null;
      if (existing) setCollision({ course: existing, exact: true });
      setError(courseErrorMessage(t, reason));
    }
  };

  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    if (locked || !trimmed || !discipline) return;
    setBusy(true);
    setError(null);
    setCollision(null);
    setSimilar([]);
    try {
      let hit: Collision | null = null;
      let near: Course[] = [];
      try {
        const found = await lookupCourse({ name: trimmed, discipline });
        if (found.exact) hit = { course: found.exact, exact: true };
        else if (found.alias_hit) hit = { course: found.alias_hit, exact: false };
        near = found.similar ?? [];
      } catch {
        // The lookup only warns; creation itself still refuses a duplicate.
      }
      if (hit) {
        setCollision(hit);
        return;
      }
      if (near.length > 0) {
        setSimilar(near.slice(0, 3));
        return;
      }
      await create();
    } finally {
      setBusy(false);
    }
  };

  const createAnyway = async () => {
    if (locked) return;
    setBusy(true);
    setError(null);
    setSimilar([]);
    try {
      await create();
    } finally {
      setBusy(false);
    }
  };

  const suggest = async () => {
    if (locked) return;
    setBusy(true);
    setNote(null);
    try {
      const result = await suggestCourseName({
        session_id: sessionId,
        ...(proposalId ? { proposal_id: proposalId } : {}),
      });
      if (result.suggested_name && !nameEdited.current) {
        setName(result.suggested_name);
      }
      if (result.suggested_discipline) {
        setDiscipline((current) => current || result.suggested_discipline);
      }
    } catch {
      // 503 suggestion_unavailable must never block creating the course.
      setNote(t("No name could be suggested right now. Type one instead."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      data-testid="course-create-form"
      onSubmit={(event) => void submit(event)}
      className="space-y-2.5"
    >
      <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
        <label className="block min-w-0 flex-[2]">
          <span className="text-[10.5px] text-[var(--muted-foreground)]">
            {t("Course name")}
          </span>
          <input
            value={name}
            disabled={locked}
            maxLength={80}
            onChange={(event) => {
              nameEdited.current = true;
              setName(event.target.value);
              setCollision(null);
              setSimilar([]);
            }}
            placeholder={t("e.g. Linear algebra")}
            className={`mt-1 ${FIELD_CLASS}`}
          />
        </label>
        <DisciplineFields
          discipline={discipline}
          disciplineSub={disciplineSub}
          disabled={locked}
          onDiscipline={(value) => {
            setDiscipline(value);
            setDisciplineSub("");
            setCollision(null);
            setSimilar([]);
          }}
          onDisciplineSub={setDisciplineSub}
        />
      </div>
      {collision ? (
        <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-[var(--muted-foreground)]">
          <span>
            {collision.exact
              ? t("“{{name}}” is already one of your courses.", {
                  name: collision.course.canonical_name,
                })
              : t("“{{name}}” is another name of your course “{{course}}”.", {
                  name: trimmed,
                  course: collision.course.canonical_name,
                })}
          </span>
          <button
            type="button"
            disabled={locked}
            onClick={() => void join(collision.course)}
            className="rounded-full bg-[var(--primary)] px-3 py-1 text-[11.5px] font-medium text-[var(--primary-foreground)] disabled:opacity-50"
          >
            {t("File under the existing course")}
          </button>
        </div>
      ) : null}
      {similar.length > 0 ? (
        <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-[var(--muted-foreground)]">
          <span>{t("Similar courses:")}</span>
          {similar.map((course) => (
            <button
              key={course.course_id}
              type="button"
              disabled={locked}
              onClick={() => void join(course)}
              className="rounded-full border border-[var(--border)] px-2.5 py-1 text-[11.5px] text-[var(--foreground)] hover:bg-[var(--accent)] disabled:opacity-50"
            >
              {t("File under “{{name}}”", { name: course.canonical_name })}
            </button>
          ))}
          <button
            type="button"
            disabled={locked}
            onClick={() => void createAnyway()}
            className="rounded-full px-2.5 py-1 text-[11.5px] text-[var(--primary)] hover:underline disabled:opacity-50"
          >
            {t("Make a separate course")}
          </button>
        </div>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="submit"
          disabled={locked || !trimmed || !discipline}
          className="inline-flex items-center gap-1.5 rounded-full bg-[var(--primary)] px-3 py-1.5 text-[11.5px] font-medium text-[var(--primary-foreground)] transition hover:bg-[var(--primary-hover)] disabled:opacity-50"
        >
          {busy && <Loader2 className="h-3 w-3 animate-spin" />}
          {submitLabel ?? t("New course")}
        </button>
        {!trimmed && (
          <button
            type="button"
            disabled={locked}
            onClick={() => void suggest()}
            className="inline-flex items-center gap-1 rounded-full px-2.5 py-1.5 text-[11.5px] text-[var(--muted-foreground)] hover:bg-[var(--accent)] disabled:opacity-50"
          >
            <Sparkles className="h-3 w-3" />
            {t("Suggest a name")}
          </button>
        )}
        {note && (
          <span className="text-[11px] text-[var(--muted-foreground)]">{note}</span>
        )}
      </div>
      {error && (
        <p role="alert" className="text-[11.5px] text-red-600 dark:text-red-400">
          {error}
        </p>
      )}
    </form>
  );
}
