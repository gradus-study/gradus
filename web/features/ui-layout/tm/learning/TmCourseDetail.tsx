// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { BookOpen, ChevronLeft, ChevronRight, MessageSquare } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAcademicMetadata, useDisciplineLabel } from "@/hooks/useAcademicMetadata";
import { AcademicMetadataRetry } from "@/components/AcademicMetadataRetry";
import { ChapterPractice } from "@/components/learning/practice/ChapterPractice";
import { demoCanDoOverlay } from "@/lib/kp-can-do";
import type { CourseBook } from "@/lib/course-api";
import type { MapModule } from "@/lib/learning-api";
import { LEARNING_HUB, chatSessionRoute } from "@/lib/learning-routes";
import { notify } from "@/lib/notifications";
import { formatRelativeTime } from "@/lib/relative-time";
import { knowledgeBaseRoute } from "@/lib/resource-routes";
import { courseBookUnavailableLabel, findCourseBook } from "@/lib/course-book-availability";
import { displaySessionTitle } from "@/lib/session-title";
import { Button } from "@/shared/ui";
import { useExpandedSections } from "@/shared/ui/useExpandedSections";

import { CourseMenu } from "./CourseMenu";
import { MasteryDots } from "./MasteryDots";
import {
  courseBooks,
  currentModule,
  moduleLevel,
  summarizeCourse,
  timeMs,
  type CourseSummary,
} from "./my-learning";
import { SectionKnowledgePoints } from "./SectionKnowledgePoints";
import { TmPageHead } from "./TmPageHead";
import { useCourseActions, useCourseData } from "./useCourseData";

type Tab = "chats" | "books" | "practice";
const TABS: readonly Tab[] = ["chats", "books", "practice"];

/**
 * A course's page: its progress and outline, then its
 * conversations, books and reviews. "Start learning" opens a new conversation
 * in the course; "⋯" renames or archives it. An archived course is not shown
 * here: it lives under Account › Archived until it is restored.
 */
export function TmCourseDetail({ courseId }: { courseId: string }) {
  const { t } = useTranslation();
  const router = useRouter();
  const { state, retry, reload } = useCourseData({
    status: "",
    pathOf: (courses) => courses.find((course) => course.course_id === courseId)?.path_id ?? null,
  });
  const course = state.status === "ready" ? state.data.courses.find((item) => item.course_id === courseId) ?? null : null;
  const archived = course?.status === "archived";

  // Archived (here, or by its "⋯" just now): back to "My learning".
  const left = useRef(false);
  useEffect(() => {
    if (!archived || !course || left.current) return;
    left.current = true;
    notify(t("shell.course.isArchived", { name: course.canonical_name }));
    router.replace(LEARNING_HUB);
  }, [archived, course, router, t]);

  const summary = useMemo(
    () =>
      state.status === "ready" && course
        ? summarizeCourse(
            course,
            state.data.topics.find((topic) => topic.path_id === course.path_id) ?? null,
            state.data.map,
            state.data.sessions,
            state.data.now,
          )
        : null,
    [state, course],
  );

  const back = (
    <Link href={LEARNING_HUB} prefetch={false} className="tm-backlink">
      <ChevronLeft size={16} strokeWidth={1.8} aria-hidden />
      <span>{t("shell.myLearning")}</span>
    </Link>
  );

  return (
    <section className="tm-page-scroll" aria-label={course?.canonical_name ?? t("shell.course.detail")}>
      <TmPageHead title={back} />
      <div className="tm-page">
        {state.status === "loading" || archived ? (
          <div className="tm-skeleton tm-learning-skeleton" aria-busy="true" aria-label={t("shell.ref.loading")}>
            {[0, 1, 2, 3].map((index) => (
              <span key={index} />
            ))}
          </div>
        ) : state.status === "failed" ? (
          <p className="tm-empty-tip" role="alert">
            {t("shell.learning.loadFailed")}{" "}
            <button type="button" className="tm-link-button" onClick={retry}>
              {t("shell.retry")}
            </button>
          </p>
        ) : !summary ? (
          <p className="tm-empty-tip">{t("shell.course.notFound")}</p>
        ) : (
          <CourseBody
            summary={summary}
            onReviewed={reload}
            onArchived={() => {
              // Its own notice said where it went; the redirect above must not repeat it.
              left.current = true;
              router.replace(LEARNING_HUB);
            }}
          />
        )}
      </div>
    </section>
  );
}

function CourseBody({
  summary,
  onReviewed,
  onArchived,
}: {
  summary: CourseSummary;
  onReviewed: () => void;
  onArchived: () => void;
}) {
  const { t } = useTranslation();
  const { start } = useCourseActions();
  const { data, failed } = useAcademicMetadata();
  const disciplineLabel = useDisciplineLabel();
  const { course, topic } = summary;
  const planning = course.path_status !== "final";
  const modules = [...(topic?.map.modules ?? [])].sort((a, b) => a.order - b.order);
  const current = currentModule(topic);
  const books = courseBooks(topic);
  const counts: Record<Tab, number> = { chats: summary.sessions.length, books: books.length, practice: summary.due };
  const [tab, setTab] = useState<Tab>("chats");
  // Each section opens its knowledge points; the choice is remembered per course.
  const expanded = useExpandedSections(`course:${course.path_id}`);
  const canDoOverlay = demoCanDoOverlay();

  return (
    <>
      <div className="tm-course-head">
        <div className="tm-course-head-text">
          <h1 className="tm-course-name">
            <span className="tm-course-name-text">{course.canonical_name}</span>
            <span className="tm-disc">{disciplineLabel(course.discipline)}</span>
            <AcademicMetadataRetry />
          </h1>
          {planning ? (
            <p className="tm-course-meta">{t("shell.planning")}</p>
          ) : (
            <div className="tm-course-progress">
              <span
                className="tm-progress"
                role="progressbar"
                aria-valuenow={summary.percent}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-label={t("shell.course.progress")}
              >
                <i style={{ width: `${summary.percent}%` }} />
              </span>
              <span className="tm-lrow-pct">{`${summary.percent}%`}</span>
            </div>
          )}
        </div>
        <div className="tm-course-actions">
          {!planning && <Button onClick={() => start(summary)}>{t("shell.course.start")}</Button>}
          <CourseMenu course={course} onArchived={onArchived} />
        </div>
      </div>

      <section className="tm-panelbox" aria-labelledby="tm-course-outline">
        <h2 id="tm-course-outline" className="tm-panelbox-title">
          <span>{t("shell.course.outline")}</span>
          {modules.length > 0 && (
            <span className="tm-legend" aria-hidden>
              <MasteryDots level={1} /> {t("shell.course.level1")}
              <MasteryDots level={2} /> {t("shell.course.level2")}
              <MasteryDots level={3} /> {t("shell.course.level3")}
            </span>
          )}
        </h2>
        {modules.length ? (
          <ol className="tm-outline">
            {modules.map((module) => {
              const isCurrent = module.id === current?.id;
              const listId = `tm-outline-kps-${module.id}`;
              const open = expanded.isOpen(module.id);
              return (
                <li key={module.id} data-current={isCurrent || undefined}>
                  <button
                    type="button"
                    className="tm-outline-head"
                    aria-expanded={open}
                    aria-controls={listId}
                    onClick={() => expanded.toggle(module.id)}
                  >
                    <ChevronRight
                      size={16}
                      strokeWidth={1.8}
                      aria-hidden
                      className={`tm-outline-chevron${open ? " is-open" : ""}`}
                    />
                    {!failed && (
                      <MasteryDots level={moduleLevel(module, data?.mastery_thresholds)} labelled />
                    )}
                    <span className="tm-outline-name">{module.name}</span>
                    <span className="tm-outline-mastered">
                      {t("shell.course.masteredCount", {
                        done: module.mastered,
                        total: module.total,
                      })}
                    </span>
                    {isCurrent && <span className="tm-current-badge">{t("shell.course.current")}</span>}
                  </button>
                  <AcademicMetadataRetry />
                  {open ? (
                    <SectionKnowledgePoints
                      id={listId}
                      module={module}
                      canDoOverlay={canDoOverlay}
                    />
                  ) : null}
                </li>
              );
            })}
          </ol>
        ) : (
          <p className="tm-empty-tip">{planning ? t("shell.course.outlinePlanning") : t("shell.course.noOutline")}</p>
        )}
      </section>

      <Tabs tab={tab} onTab={setTab} counts={counts} />
      <div role="tabpanel" id={`tm-course-panel-${tab}`} aria-labelledby={`tm-course-tab-${tab}`} tabIndex={0}>
        {tab === "chats" && <CourseChats summary={summary} />}
        {tab === "books" && <CourseBooks books={books} courseBooks={course.books} />}
        {tab === "practice" && <CoursePractice summary={summary} modules={modules} onReviewed={onReviewed} />}
      </div>
    </>
  );
}

function Tabs({ tab, onTab, counts }: { tab: Tab; onTab: (tab: Tab) => void; counts: Record<Tab, number> }) {
  const { t } = useTranslation();
  const labels: Record<Tab, string> = {
    chats: t("shell.course.chats"),
    books: t("shell.course.books"),
    practice: t("shell.course.practice"),
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    const jump =
      event.key === "Home" ? TABS[0] : event.key === "End" ? TABS[TABS.length - 1] : null;
    if (!step && !jump) return;
    event.preventDefault();
    const next = jump ?? TABS[(TABS.indexOf(tab) + step + TABS.length) % TABS.length];
    onTab(next);
    document.getElementById(`tm-course-tab-${next}`)?.focus();
  };
  return (
    <div role="tablist" aria-label={t("shell.course.sections")} className="tm-tabs" onKeyDown={onKeyDown}>
      {TABS.map((key) => (
        <button
          key={key}
          id={`tm-course-tab-${key}`}
          type="button"
          role="tab"
          aria-selected={tab === key}
          aria-controls={`tm-course-panel-${key}`}
          tabIndex={tab === key ? 0 : -1}
          className="tm-tab"
          onClick={() => onTab(key)}
        >
          {labels[key]} <span className="tm-tab-count">{counts[key]}</span>
        </button>
      ))}
    </div>
  );
}

function CourseChats({ summary }: { summary: CourseSummary }) {
  const { t, i18n } = useTranslation();
  if (!summary.sessions.length) return <p className="tm-empty-tip">{t("shell.course.noChats")}</p>;
  return (
    <ul className="tm-list">
      {summary.sessions.map((session) => (
        <li key={session.session_id}>
          <Link href={chatSessionRoute(session.session_id)} prefetch={false} className="tm-list-row">
            <MessageSquare size={16} strokeWidth={1.6} aria-hidden />
            <span className="tm-list-title">{displaySessionTitle(session.title, t("shell.untitled"))}</span>
            <span className="tm-list-meta">{formatRelativeTime(timeMs(session.updated_at) / 1000, i18n.language)}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function CourseBooks({
  books,
  courseBooks: courseBookRecords,
}: {
  books: ReturnType<typeof courseBooks>;
  courseBooks: CourseBook[];
}) {
  const { t } = useTranslation();
  if (!books.length) return <p className="tm-empty-tip">{t("shell.course.noBooks")}</p>;
  return (
    <ul className="tm-list">
      {books.map((book) => {
        const libraryName = typeof book.metadata?.kb_name === "string" ? book.metadata.kb_name : null;
        const courseBook = findCourseBook(courseBookRecords, {
          document_key: book.source_id,
          kb_name: libraryName,
        });
        const unavailable = book.available === false || courseBook?.available === false;
        const reason = courseBookUnavailableLabel(courseBook?.unavailable_reason, t) ||
          (unavailable ? t("Unavailable") : "");
        const removed = book.kind === "book";
        const kb = !removed && libraryName ? libraryName : "";
        const content = (
          <>
            <BookOpen size={16} strokeWidth={1.6} aria-hidden />
            <span className={`tm-list-title${unavailable ? " line-through text-[var(--muted-foreground)]" : ""}`}>
              {book.label}
            </span>
            {removed ? <span className="tm-list-meta">{t("Removed material")}</span> : null}
            {reason ? <span className="tm-list-meta">{reason}</span> : null}
            {kb ? <span className="tm-list-meta">{kb}</span> : null}
          </>
        );
        return (
          <li key={book.id}>
            {kb && !unavailable ? (
              <Link href={knowledgeBaseRoute(kb)} prefetch={false} className="tm-list-row">
                {content}
              </Link>
            ) : (
              <div className="tm-list-row is-static">{content}</div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function CoursePractice({
  summary,
  modules,
  onReviewed,
}: {
  summary: CourseSummary;
  modules: MapModule[];
  onReviewed: () => void;
}) {
  const { t } = useTranslation();
  const { review } = useCourseActions();
  return (
    <>
      <div className="tm-practice-head">
        <span className="tm-list-meta">{t("shell.course.dueCount", { count: summary.due })}</span>
        {summary.due > 0 && (
          <Button size="sm" onClick={() => review(summary)}>
            {t("shell.course.review")}
          </Button>
        )}
      </div>
      {summary.dueTitles.length > 0 && (
        <ul className="tm-list">
          {summary.dueTitles.map((title, index) => (
            <li key={`${index}:${title}`} className="tm-list-row is-static">
              <span className="tm-list-title">{title}</span>
            </li>
          ))}
        </ul>
      )}
      <ChapterPractice pathId={summary.course.path_id} modules={modules} onSessionEnd={onReviewed} />
    </>
  );
}
