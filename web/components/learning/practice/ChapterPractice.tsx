"use client";
// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Practice a course chapter: pick the chapter, pick the count,
 * then work the questions here in the main area — there is no "practice this
 * section" shortcut on the course outline.
 */

import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ChevronRight, Loader2 } from "lucide-react";

import { loadChapterQuestionIds } from "@/lib/chapter-practice";
import type { MapModule } from "@/lib/learning-api";
import { PRACTICE_COUNT_DEFAULT, readPracticeCount, savePracticeCount } from "@/lib/practice-count";

import { PracticeCountDialog } from "./PracticeCountDialog";
import { PracticeSession } from "./PracticeSession";

export function ChapterPractice({
  pathId,
  modules,
  onSessionEnd,
}: {
  pathId: string;
  modules: MapModule[];
  onSessionEnd?: () => void;
}) {
  const { t } = useTranslation();
  const [picking, setPicking] = useState<MapModule | null>(null);
  const [initialCount, setInitialCount] = useState(PRACTICE_COUNT_DEFAULT);
  const [loadingId, setLoadingId] = useState("");
  const [message, setMessage] = useState("");
  const [session, setSession] = useState<{ ids: number[]; title: string } | null>(null);
  // A ref, not the loading state: two clicks in the same tick must not both
  // start a load for the same chapter.
  const starting = useRef(false);

  if (session) {
    return (
      <div className="mt-6">
        <p className="mb-3 text-sm font-semibold">{session.title}</p>
        <PracticeSession
          ids={session.ids}
          onClose={() => {
            setSession(null);
            onSessionEnd?.();
          }}
          backLabel={t("Back to course")}
        />
      </div>
    );
  }

  function pick(chapter: MapModule) {
    setMessage("");
    setInitialCount(readPracticeCount("chapter"));
    setPicking(chapter);
  }

  async function start(count: number) {
    const chapter = picking;
    if (!chapter || starting.current) return;
    starting.current = true;
    savePracticeCount("chapter", count);
    setPicking(null);
    setLoadingId(chapter.id);
    setMessage("");
    try {
      const ids = await loadChapterQuestionIds(pathId, chapter, count);
      if (ids.length) setSession({ ids, title: chapter.name });
      else setMessage(t("No questions for this chapter yet."));
    } catch {
      // The reader sees a translated message, never a raw transport error.
      setMessage(t("Could not load questions for this chapter."));
    } finally {
      starting.current = false;
      setLoadingId("");
    }
  }

  if (!modules.length) return null;

  return (
    <section className="mt-6" aria-labelledby="practice-by-chapter">
      <h3 id="practice-by-chapter" className="mb-2 text-sm font-semibold">
        {t("Practice by chapter")}
      </h3>
      <ul className="divide-y divide-border rounded-xl border border-border">
        {modules.map((chapter) => (
          <li key={chapter.id}>
            <button
              type="button"
              onClick={() => pick(chapter)}
              disabled={!!loadingId}
              aria-busy={loadingId === chapter.id || undefined}
              className="flex min-h-11 w-full items-center justify-between gap-3 px-4 py-2 text-left text-sm hover:bg-muted disabled:opacity-50"
            >
              <span className="min-w-0 truncate">{chapter.name}</span>
              {loadingId === chapter.id ? (
                <>
                  <span className="sr-only">{t("Loading…")}</span>
                  <Loader2 size={16} className="shrink-0 animate-spin text-muted-foreground" aria-hidden />
                </>
              ) : (
                <ChevronRight size={16} className="shrink-0 text-muted-foreground" aria-hidden />
              )}
            </button>
          </li>
        ))}
      </ul>
      {message && (
        <p role="status" className="mt-3 text-sm text-muted-foreground">
          {message}
        </p>
      )}
      <PracticeCountDialog
        key={picking?.id ?? "closed"}
        open={!!picking}
        title={picking?.name ?? t("Practice by chapter")}
        initialCount={initialCount}
        onClose={() => setPicking(null)}
        onStart={(count) => void start(count)}
      />
    </section>
  );
}
