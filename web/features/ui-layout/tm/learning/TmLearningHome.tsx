// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import Link from "next/link";
import { useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useDisciplineLabel } from "@/hooks/useAcademicMetadata";
import { AcademicMetadataRetry } from "@/components/AcademicMetadataRetry";
import { courseDetailRoute } from "@/lib/learning-routes";
import { formatRelativeTime } from "@/lib/relative-time";
import { Button } from "@/shared/ui";

import { summarizeCourses, type CourseSummary } from "./my-learning";
import { TmNewCourseDialog } from "./TmNewCourseDialog";
import { TmPageHead } from "./TmPageHead";
import { useCourseActions, useCourseData } from "./useCourseData";

/**
 * "My learning" in Gradus: today's next step,
 * the courses being learned, last studied first (those left for
 * a month folded away), then the notebooks. A course row only shows the
 * course; it opens the course's page. Archived and planning courses are not
 * listed (archived ones are under Account › Archived).
 */
export function TmLearningHome() {
  const { t } = useTranslation();
  const { state, retry } = useCourseData();
  const [idleOpen, setIdleOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const createTriggerRef = useRef<HTMLButtonElement | null>(null);
  const lists = useMemo(
    () =>
      state.status === "ready"
        ? summarizeCourses(state.data)
        : { recent: [] as CourseSummary[], idle: [] as CourseSummary[] },
    [state],
  );
  const all = [...lists.recent, ...lists.idle];

  return (
    <section className="tm-page-scroll" aria-labelledby="tm-learning-title">
      <TmPageHead
        title={
          <h1 id="tm-learning-title" className="tm-chat-title">
            {t("shell.myLearning")}
          </h1>
        }
        actions={
          // Creating a course opens its dialog here, no page jump.
          <button
            type="button"
            ref={createTriggerRef}
            className="tm-page-action"
            aria-haspopup="dialog"
            onClick={() => setCreateOpen(true)}
          >
            <Plus size={16} strokeWidth={1.8} aria-hidden />
            <span>{t("shell.course.new")}</span>
          </button>
        }
      />
      <div className="tm-page">
        {state.status === "loading" ? (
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
        ) : all.length === 0 ? (
          <>
            <h2 className="tm-lsec">{t("shell.courses")}</h2>
            <p className="tm-empty-tip">{t("shell.learning.noCourses")}</p>
          </>
        ) : (
          <>
            <Today summaries={all} />
            <h2 className="tm-lsec">{t("shell.courses")}</h2>
            {lists.recent.length > 0 && <CourseRows items={lists.recent} />}
            {lists.idle.length > 0 && (
              <>
                <button
                  type="button"
                  className="tm-idle-toggle"
                  aria-expanded={idleOpen}
                  onClick={() => setIdleOpen((value) => !value)}
                >
                  {idleOpen ? (
                    <ChevronDown size={14} strokeWidth={1.8} aria-hidden />
                  ) : (
                    <ChevronRight size={14} strokeWidth={1.8} aria-hidden />
                  )}
                  {t("shell.learning.idle", { count: lists.idle.length })}
                </button>
                {idleOpen && <CourseRows items={lists.idle} idle />}
              </>
            )}
          </>
        )}
      </div>
      {createOpen && (
        <TmNewCourseDialog
          onClose={() => setCreateOpen(false)}
          returnFocusRef={createTriggerRef}
        />
      )}
    </section>
  );
}

/**
 * Today: carry on with the course studied last. Reviews start from each
 * course's badge; a total here would only repeat those badges.
 */
function Today({ summaries }: { summaries: CourseSummary[] }) {
  const { t } = useTranslation();
  const { resume } = useCourseActions();
  const top = summaries[0];
  return (
    <>
      <h2 className="tm-lsec">{t("shell.learning.today")}</h2>
      <div className="tm-today-card">
        <div className="tm-today-title">{top.course.canonical_name}</div>
        <div className="tm-today-sub">{top.current ?? t("shell.learning.notStarted")}</div>
        <Button size="sm" className="tm-today-action" onClick={() => void resume(top)}>
          {t("shell.learning.continue")}
        </Button>
      </div>
    </>
  );
}

function CourseRows({ items, idle = false }: { items: CourseSummary[]; idle?: boolean }) {
  return (
    <ul className="tm-lrows" data-idle={idle || undefined}>
      {items.map((item) => (
        <CourseRow key={item.course.course_id} item={item} />
      ))}
    </ul>
  );
}

/**
 * One course: name and discipline, progress, where it is and when it was
 * last studied, on one line; the reviews due as a badge that starts them.
 * The whole row opens the course's page.
 */
function CourseRow({ item }: { item: CourseSummary }) {
  const { t, i18n } = useTranslation();
  const disciplineLabel = useDisciplineLabel();
  const { review } = useCourseActions();
  const name = item.course.canonical_name;
  return (
    <li className="tm-lrow">
      <Link href={courseDetailRoute(item.course.course_id)} prefetch={false} className="tm-lrow-name">
        <span className="tm-lrow-title">{name}</span>
        <span className="tm-disc">{disciplineLabel(item.course.discipline)}</span>
      </Link>
      <AcademicMetadataRetry />
      <span className="tm-lrow-progress">
        <span className="tm-progress" aria-hidden>
          <i style={{ width: `${item.percent}%` }} />
        </span>
        <span className="tm-lrow-pct">{`${item.percent}%`}</span>
      </span>
      <span className="tm-lrow-meta">
        <span className="tm-lrow-current">
          {item.current ? t("shell.learning.current", { name: item.current }) : t("shell.learning.notStarted")}
        </span>
        <span className="tm-lrow-when">{formatRelativeTime(item.lastActivity / 1000, i18n.language)}</span>
      </span>
      <span className="tm-lrow-due">
        {item.due > 0 ? (
          <button
            type="button"
            className="tm-badge"
            aria-label={t("shell.learning.reviewCourse", { name, count: item.due })}
            onClick={() => review(item)}
          >
            {item.due}
          </button>
        ) : null}
      </span>
    </li>
  );
}
