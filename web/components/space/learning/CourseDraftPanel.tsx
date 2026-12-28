"use client";

// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The draft page.
 *
 * The conversational card is only a summary now; the whole draft is edited here. It is a
 * right panel: a side sheet at wide widths and the full screen on a phone. One primary action,
 * 「确认创建」, sits at the top right beside the ⋯ menu; saving is the quiet secondary action at the
 * bottom and appears only with unsaved changes.
 *
 * An AI version's changes are shown by a 3px start stripe (success / warning) with visually hidden
 * words for screen readers, plus 「只看改动」. A section the learner had written and the AI changed
 * carries 「撤回」.
 *
 * Every section opens a second level with its knowledge points (a name line, with the “can
 * do” sentence behind the ⓘ), and the version stripes extend to that level.
 *
 * The textbook list shows the checked books only; 「加教材」 opens the shared book picker
 * over the draft's textbook candidates, so a large library does not flood the sheet.
 */

import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactElement,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import {
  AlertCircle,
  BookOpen,
  Check,
  ChevronRight,
  Database,
  FileText,
  GripVertical,
  Loader2,
  MoreHorizontal,
  NotebookPen,
  Plus,
  RotateCcw,
  Search,
  Trash2,
  Undo2,
  X,
} from "lucide-react";

import {
  BookPicker,
  bookKey,
  formatAuthors,
  hasKbPrefix,
  stripKbPrefix,
  type PickerBook,
} from "@/components/knowledge/BookPicker";
import { ConfirmDialog } from "@/components/space/learning/ConfirmDialog";
import { CourseDraftKpList } from "@/components/space/learning/CourseDraftKpList";
import { MARK_SR, MARK_STRIPE } from "@/components/space/learning/draft-marks";
import { CourseDraftHistory } from "@/lib/course-draft-history";
import { moveItem, newSection, outlineToMap } from "@/lib/course-draft-outline";
import {
  attachedFileSources,
  partitionDraftCandidates,
  selectedCandidateCount,
} from "@/lib/course-draft-selection";
import { demoCanDoOverlay } from "@/lib/kp-can-do";
import { courseBookUnavailableLabel, findCourseBook } from "@/lib/course-book-availability";
import {
  abandonCourseDraft,
  addCourseDraftSource,
  announceCourseDraftChanged,
  confirmCourse,
  fetchCourseDraftVersion,
  isCourseApiError,
  listReadableLibraryBooks,
  removeCourseDraftSource,
  restoreCourseDraftVersion,
  saveCourseDraftOutline,
  setCourseDraftCandidate,
  type CourseBook,
  type CourseDraft,
  type CourseDraftCandidate,
  type CourseDraftSnapshot,
  type CourseDraftVersion,
} from "@/lib/course-api";
import type { MapModule } from "@/lib/learning-api";
import { cn } from "@/shared/ui/styles";
import { useExpandedSections } from "@/shared/ui/useExpandedSections";
import { useMenuPopover } from "@/shared/ui/useMenuPopover";
import Tooltip from "@/shared/ui/Tooltip";

const GROUP_LABELS: Record<string, string> = {
  exercise: "Exercises and solutions",
  lecture: "Lecture notes",
  standard: "Standards and specifications",
  exam_prep: "Exam preparation",
  literature: "Literature",
  contest: "Competitions",
  other: "Other",
};

/** Row actions stay out of sight until the row is hovered or focused; touch shows them. */
const ROW_ACTION_VISIBILITY =
  "opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100";
const ROW_ACTION_HIT =
  "pointer-events-none group-hover:pointer-events-auto group-focus-within:pointer-events-auto [@media(hover:none)]:pointer-events-auto";

/**
 * A transient "what is still missing" hint for a disabled control. The shared Tooltip is what keeps
 * that hint reachable on touch and keyboard; a native `title` would only appear on hover.
 */
function WithHint({
  hint,
  children,
}: {
  hint: string | null;
  children: ReactElement<{ "aria-describedby"?: string }>;
}) {
  if (!hint) return children;
  return <Tooltip label={hint}>{children}</Tooltip>;
}

function sameOutline(a: readonly MapModule[], b: readonly MapModule[]): boolean {
  return (
    a.length === b.length &&
    a.every(
      (section, index) =>
        section.id === b[index]?.id &&
        section.name === b[index]?.name &&
        section.knowledge_points.map((kp) => kp.id).join("|") ===
          b[index]?.knowledge_points.map((kp) => kp.id).join("|"),
    )
  );
}

function clock(timestamp: number, locale: string): string {
  try {
    return new Date(timestamp * 1000).toLocaleTimeString(locale || "en", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  } catch {
    return "";
  }
}

export function CourseDraftPanel({
  draft,
  sessionId,
  busy,
  streaming = false,
  onClose,
  onReload,
  onAbandoned,
  returnFocusRef,
}: {
  draft: CourseDraft;
  sessionId: string | null;
  busy: boolean;
  /** A tutor turn is running; saving and abandoning wait until it ends. */
  streaming?: boolean;
  onClose: () => void;
  onReload: () => Promise<CourseDraft | null>;
  onAbandoned: () => void;
  returnFocusRef: RefObject<HTMLElement | null>;
}) {
  const { t, i18n } = useTranslation();
  const panelRef = useRef<HTMLDivElement>(null);
  const [modules, setModules] = useState<MapModule[]>(draft.outline);
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  // A removed "other material" is part of the pending save, like a candidate toggle.
  const [removedSources, setRemovedSources] = useState<string[]>([]);
  const [newName, setNewName] = useState("");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [onlyChanged, setOnlyChanged] = useState(false);
  const [confirm, setConfirm] = useState<"abandon" | "restore" | "discard" | null>(null);
  const [restoreTarget, setRestoreTarget] = useState<CourseDraftVersion | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [bookPickerOpen, setBookPickerOpen] = useState(false);
  const [kbPickerOpen, setKbPickerOpen] = useState(false);
  const [libraryBooks, setLibraryBooks] = useState<PickerBook[]>([]);
  const [booksLoading, setBooksLoading] = useState(false);
  const [booksLoaded, setBooksLoaded] = useState(false);
  const [booksError, setBooksError] = useState("");
  const [addedBooks, setAddedBooks] = useState<PickerBook[]>([]);
  const [viewing, setViewing] = useState<CourseDraftVersion | null>(null);
  // The list endpoint ships version lines without snapshot bodies; each snapshot is fetched once,
  // when a mark needs it or the learner opens that version.
  const [snapshots, setSnapshots] = useState<Map<number, CourseDraftSnapshot>>(() => new Map());
  const snapshotsRef = useRef(snapshots);
  const snapshotFetches = useRef(new Set<number>());
  const [stale, setStale] = useState(false);
  const confirmTriggerRef = useRef<HTMLElement | null>(null);
  const menuRef = useMenuPopover<HTMLDivElement>(menuOpen, setMenuOpen);

  const status = draft.course?.path_status ?? "";
  const confirmed = status === "final";
  const confirmable = status === "designing" || (status === "draft" && draft.outline.length > 0);
  const live = !confirmed && !working && !busy;
  const candidates = useMemo(
    () => draft.groups.flatMap((group) => group.candidates),
    [draft.groups],
  );
  const { textbooks, uploads, libraries } = partitionDraftCandidates(candidates);
  // The sheet lists only the books already in the course; the rest stay one search away in the
  // picker. `textbooks` itself still feeds the footer count and the save loop.
  const listedTextbooks = textbooks.filter((candidate) => checked[candidate.id] ?? candidate.checked);
  const listedUploads = uploads.filter((candidate) => checked[candidate.id] ?? candidate.checked);
  const attachedBooks = attachedFileSources(draft.attached, removedSources);
  const listedBookKeys = [
    ...listedTextbooks.map((candidate) =>
      bookKey({
        kb_id: candidate.kb_id,
        kb_name: candidate.kb_name,
        document_key: candidate.source_id,
      }),
    ),
    ...listedUploads.map((candidate) =>
      bookKey({
        kb_id: candidate.kb_id,
        kb_name: candidate.kb_name,
        document_key: candidate.source_id,
      }),
    ),
    ...attachedBooks.map((source) =>
      bookKey({
        kb_id: source.kb_id,
        kb_name: source.kb_name ?? "",
        document_key: source.source_id,
      }),
    ),
    ...addedBooks.map((book) => bookKey(book)),
  ];
  const listedLibraries = libraries.filter((candidate) => checked[candidate.id] ?? candidate.checked);
  const listedLibraryIds = listedLibraries.map((candidate) => candidate.id);
  const others = (draft.attached ?? []).filter(
    (source) =>
      !source.candidate_id && source.kind !== "file" && !removedSources.includes(source.id),
  );
  const changes = CourseDraftHistory.changes(draft, snapshots);
  const removed = CourseDraftHistory.removed(draft, snapshots);
  const kpChanges = CourseDraftHistory.knowledgePointChanges(draft, snapshots);
  const changeCount = CourseDraftHistory.changeCount(draft, snapshots);
  // A save can replace the AI version that was marked; the toggle then has nothing to show.
  const onlyMarked = onlyChanged && changeCount > 0;
  const marksById = new Map(changes.map((change) => [change.id, change]));
  const expanded = useExpandedSections(`draft:${draft.path_id}`);
  const versionExpanded = useExpandedSections(
    `draft-version:${draft.path_id}:${viewing?.version ?? 0}`,
  );
  const canDoOverlay = demoCanDoOverlay();
  const version = CourseDraftHistory.version(draft);
  const userModified = CourseDraftHistory.userModified(draft);

  const ensureSnapshots = useCallback(
    (numbers: (number | undefined)[]) => {
      for (const number of numbers) {
        if (!number || snapshotsRef.current.has(number) || snapshotFetches.current.has(number)) {
          continue;
        }
        // Tests and any inline snapshot the server still ships need no fetch.
        if (
          CourseDraftHistory.versions(draft).some(
            (item) => item.version === number && item.snapshot,
          )
        ) {
          continue;
        }
        snapshotFetches.current.add(number);
        void fetchCourseDraftVersion(draft.path_id, number)
          .then((item) => {
            if (!item.snapshot) return;
            const next = new Map(snapshotsRef.current);
            next.set(number, item.snapshot);
            snapshotsRef.current = next;
            setSnapshots(next);
          })
          .catch(() => {
            // The marks stay off until the next reload; the draft itself is on screen.
          })
          .finally(() => snapshotFetches.current.delete(number));
      }
    },
    [draft],
  );

  useEffect(() => {
    const current = CourseDraftHistory.current(draft);
    if (current?.author !== "ai") return;
    const learner = [...CourseDraftHistory.versions(draft)]
      .reverse()
      .find((item) => item.author === "user");
    ensureSnapshots([
      current.version,
      CourseDraftHistory.previous(draft)?.version,
      learner?.version,
    ]);
  }, [draft, ensureSnapshots]);

  useEffect(() => {
    if (viewing) ensureSnapshots([viewing.version]);
  }, [ensureSnapshots, viewing]);

  const needsLibraryAuthors =
    !onlyMarked &&
    (listedTextbooks.some(
      (candidate) => candidate.source_id && !candidate.authors?.length,
    ) ||
      attachedBooks.some((source) => source.source_id && !source.authors?.length));

  useEffect(() => {
    if (onlyMarked || booksLoaded || (!bookPickerOpen && !needsLibraryAuthors)) return;
    let cancelled = false;
    setBooksLoading(true);
    setBooksError("");
    listReadableLibraryBooks()
      .then((list) => {
        if (cancelled) return;
        setLibraryBooks(list);
        setBooksLoaded(true);
        setBooksLoading(false);
      })
      .catch((reason) => {
        if (cancelled) return;
        setBooksError(reason instanceof Error ? reason.message : t("Failed to load books"));
        setBooksLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [onlyMarked, bookPickerOpen, needsLibraryAuthors, booksLoaded, t]);

  const syncWorkingCopy = useCallback((next: CourseDraft) => {
    setModules(next.outline);
    setRemovedSources([]);
    setAddedBooks([]);
    setChecked(
      Object.fromEntries(
        next.groups.flatMap((group) => group.candidates).map((candidate) => [
          candidate.id,
          candidate.checked,
        ]),
      ),
    );
  }, []);

  // A reload (the tutor revised, the learner saved) replaces the working copy — but never silently
  // while the learner has unsaved edits: a new version then shows 「有新版本」 with an explicit
  // reload action instead. `adoptNextRef` marks reloads that follow the learner's own save,
  // restore or confirm, where adopting the server copy is what they asked for.
  const dirtyRef = useRef(false);
  const adoptNextRef = useRef(false);
  const baseVersionRef = useRef(CourseDraftHistory.version(draft));
  useEffect(() => {
    const adopt = adoptNextRef.current;
    adoptNextRef.current = false;
    const nextVersion = CourseDraftHistory.version(draft);
    if (!adopt && dirtyRef.current) {
      if (nextVersion !== baseVersionRef.current) setStale(true);
      return;
    }
    baseVersionRef.current = nextVersion;
    setStale(false);
    syncWorkingCopy(draft);
  }, [draft, syncWorkingCopy]);

  const loadLatest = () => {
    baseVersionRef.current = CourseDraftHistory.version(draft);
    setStale(false);
    syncWorkingCopy(draft);
  };

  // Keyboard reordering lives on the drag handle (Arrow Up / Down); the moved row keeps focus.
  const moveSection = (from: number, to: number) => {
    const id = modules[from]?.id;
    setModules((current) => moveItem(current, from, to));
    if (id) {
      requestAnimationFrame(() => {
        panelRef.current
          ?.querySelector<HTMLElement>(`[data-reorder-id="${CSS.escape(id)}"]`)
          ?.focus();
      });
    }
  };

  useEffect(() => {
    const returnTo = returnFocusRef.current;
    const frame = requestAnimationFrame(() => panelRef.current?.focus());
    return () => {
      cancelAnimationFrame(frame);
      // Back to whatever opened the page: the card body or its primary button.
      if (returnTo && document.contains(returnTo)) returnTo.focus();
    };
  }, [returnFocusRef]);

  const materialsChanged =
    candidates.some(
      (candidate) => (checked[candidate.id] ?? candidate.checked) !== candidate.checked,
    ) ||
    removedSources.length > 0 ||
    addedBooks.length > 0;
  const dirty = !sameOutline(modules, draft.outline) || materialsChanged;
  dirtyRef.current = dirty;

  const requestClose = useCallback(() => {
    if (dirty) {
      confirmTriggerRef.current = document.activeElement as HTMLElement | null;
      setConfirm("discard");
      return;
    }
    onClose();
  }, [dirty, onClose]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (menuOpen || historyOpen || confirm || viewing) return;
      event.stopPropagation();
      requestClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [confirm, historyOpen, menuOpen, requestClose, viewing]);

  const run = async (action: () => Promise<unknown>): Promise<boolean> => {
    setWorking(true);
    setError(null);
    try {
      await action();
      return true;
    } catch (reason) {
      const statusCode = isCourseApiError(reason) ? reason.status : 0;
      setError(
        statusCode === 409
          ? t("This draft was updated meanwhile; the latest version is shown.")
          : t("The change was not saved. Please retry."),
      );
      // A 409 means the server holds a newer draft; reload it so the learner sees what won.
      if (statusCode === 409) void onReload();
      return false;
    } finally {
      setWorking(false);
    }
  };

  const save = async () => {
    if (!dirty) return;
    const summary = CourseDraftHistory.editSummary(
      draft.outline,
      modules,
      materialsChanged,
      t,
    );
    const ok = await run(async () => {
      // Materials first, then the map. Every material write bumps the path revision and returns the
      // fresh draft, so the map write below carries the revision the server now holds — otherwise
      // the save would race its own toggles with 409.
      let revision = draft.path_revision;
      for (const sourceId of removedSources) {
        revision = (await removeCourseDraftSource(draft.path_id, sourceId)).path_revision;
      }
      for (const candidate of candidates) {
        const next = checked[candidate.id] ?? candidate.checked;
        if (next !== candidate.checked) {
          revision = (await setCourseDraftCandidate(draft.path_id, candidate.id, next)).path_revision;
        }
      }
      for (const book of addedBooks) {
        const kbId = book.kb_id ?? "";
        if (!kbId) continue;
        revision = (
          await addCourseDraftSource(draft.path_id, {
            kb_id: kbId,
            document_key: book.document_key,
            title: book.title,
          })
        ).path_revision;
      }
      await saveCourseDraftOutline(
        draft.path_id,
        outlineToMap(modules),
        revision,
        { editSummary: summary, sessionId },
      );
    });
    if (ok) {
      adoptNextRef.current = true;
      announceCourseDraftChanged({ pathId: draft.path_id, kind: "saved" });
      const next = await onReload();
      if (!next) setError(t("The course draft could not be loaded."));
    }
  };

  const withdraw = async (section: MapModule) => {
    const learnerName = CourseDraftHistory.learnerName(draft, section.id, snapshots);
    if (learnerName === null) return;
    const next = modules.map((item) =>
      item.id === section.id ? { ...item, name: learnerName } : item,
    );
    const ok = await run(() =>
      saveCourseDraftOutline(
        draft.path_id,
        outlineToMap(next),
        draft.path_revision,
        {
          editSummary: t("You undid an AI change: {{name}}", { name: section.name }),
          sessionId,
        },
      ),
    );
    if (ok) {
      adoptNextRef.current = true;
      setModules(next);
      announceCourseDraftChanged({ pathId: draft.path_id, kind: "saved" });
      await onReload();
    }
  };

  const confirmCreate = async () => {
    if (!draft.course) return;
    const ok = await run(() => confirmCourse(draft.course!.course_id));
    if (ok) {
      adoptNextRef.current = true;
      announceCourseDraftChanged({ pathId: draft.path_id, kind: "confirmed" });
      await onReload();
    }
  };

  const abandon = async () => {
    const ok = await run(() => abandonCourseDraft(draft.path_id, sessionId));
    setConfirm(null);
    if (ok) {
      announceCourseDraftChanged({ pathId: draft.path_id, kind: "abandoned" });
      onAbandoned();
    }
  };

  const restore = async () => {
    if (!restoreTarget) return;
    const ok = await run(() =>
      restoreCourseDraftVersion(draft.path_id, restoreTarget.version, sessionId),
    );
    setConfirm(null);
    if (ok) {
      adoptNextRef.current = true;
      setRestoreTarget(null);
      setViewing(null);
      announceCourseDraftChanged({ pathId: draft.path_id, kind: "restored" });
      await onReload();
    }
  };

  const requestRestore = (
    version: CourseDraftVersion,
    trigger: HTMLElement,
  ) => {
    confirmTriggerRef.current = trigger;
    setRestoreTarget(version);
    setConfirm("restore");
  };

  const headerActions = confirmed ? (
    <span className="inline-flex items-center gap-1 rounded-full bg-[var(--success-surface)] px-2.5 py-1 text-[11.5px] text-[var(--success)]">
      <Check className="h-3.5 w-3.5" />
      {t("Confirmed")}
    </span>
  ) : (
    <>
      <WithHint hint={confirmable ? null : t("Available once the tutor has drafted the outline.")}>
        <button
          type="button"
          disabled={!live || !confirmable}
          onClick={() => void confirmCreate()}
          className="inline-flex h-11 shrink-0 items-center gap-1.5 rounded-xl bg-[var(--primary)] px-3.5 text-[13px] font-medium text-[var(--primary-foreground)] disabled:opacity-40 sm:h-9"
        >
          <Check className="h-3.5 w-3.5" />
          {t("Confirm creation")}
        </button>
      </WithHint>
      <div ref={menuRef} className="relative">
        <button
          type="button"
          aria-label={t("Draft options")}
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen((open) => !open)}
          className="inline-flex h-11 w-11 items-center justify-center rounded-xl text-[var(--muted-foreground)] hover:bg-[var(--accent)] sm:h-9 sm:w-9"
        >
          <MoreHorizontal className="h-4 w-4" />
        </button>
        {menuOpen ? (
          <div
            role="menu"
            className="absolute right-0 top-full z-20 mt-1.5 w-44 rounded-xl border border-[var(--border)] bg-[var(--popover)] p-1.5 text-xs shadow-xl"
          >
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setMenuOpen(false);
                setHistoryOpen(true);
              }}
              className="flex min-h-11 w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left hover:bg-[var(--accent)]"
            >
              <NotebookPen className="h-3.5 w-3.5" />
              {t("Version history")}
            </button>
            <button
              type="button"
              role="menuitem"
              disabled={working || streaming}
              onClick={(event) => {
                confirmTriggerRef.current = event.currentTarget;
                setMenuOpen(false);
                setConfirm("abandon");
              }}
              className="flex min-h-11 w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[var(--destructive)] hover:bg-[var(--destructive)]/10 disabled:opacity-40"
            >
              <Trash2 className="h-3.5 w-3.5" />
              {t("Abandon planning")}
            </button>
          </div>
        ) : null}
      </div>
    </>
  );

  const sectionRows = (onlyMarked: boolean) =>
      modules
        .map((section, index) => ({ section, index }))
        .filter(
          ({ section }) =>
            !onlyMarked || marksById.has(section.id) || kpChanges.has(section.id),
        )
        .map(({ section, index }) => {
          const mark = marksById.get(section.id);
          const pointMarks = kpChanges.get(section.id);
          const rowId = section.id || `new-${index}`;
          const kpListId = `draft-kps-${rowId}`;
          // 「只看改动」 opens the sections whose changes are one level down, or the filter would
          // hide exactly the marks it was turned on to find.
          const open = expanded.isOpen(rowId) || Boolean(onlyMarked && pointMarks?.length);
          const learnerName =
            mark?.kind === "over"
              ? CourseDraftHistory.learnerName(draft, section.id, snapshots)
              : null;
          return (
            <li
              key={rowId}
              draggable={live}
              onDragStart={(event) => {
                event.dataTransfer.setData("text/plain", String(index));
              }}
              onDragOver={(event) => {
                if (live) event.preventDefault();
              }}
              onDrop={(event) => {
                event.preventDefault();
                const from = Number(event.dataTransfer.getData("text/plain"));
                if (Number.isInteger(from) && from !== index) {
                  setModules((current) => moveItem(current, from, index));
                }
              }}
              className="group relative rounded-lg pl-2"
            >
              {mark ? (
                <span
                  aria-hidden
                  className={`draft-mark-stripe absolute bottom-1 left-0 top-1 w-[3px] rounded-full ${MARK_STRIPE[mark.kind]}`}
                />
              ) : null}
              <div className="flex min-h-11 items-center gap-2 rounded-lg py-1 pr-1">
                {live ? (
                  <button
                    type="button"
                    data-reorder-id={section.id}
                    aria-label={t("Reorder “{{name}}”", { name: section.name })}
                    aria-describedby="draft-reorder-help"
                    aria-keyshortcuts="ArrowUp ArrowDown"
                    onKeyDown={(event) => {
                      if (event.key === "ArrowUp" && index > 0) {
                        event.preventDefault();
                        moveSection(index, index - 1);
                      } else if (event.key === "ArrowDown" && index < modules.length - 1) {
                        event.preventDefault();
                        moveSection(index, index + 1);
                      }
                    }}
                    className={`inline-flex h-11 w-9 shrink-0 cursor-grab items-center justify-center rounded-md text-[var(--muted-foreground)] hover:bg-[var(--accent)] ${ROW_ACTION_VISIBILITY} ${ROW_ACTION_HIT}`}
                  >
                    <GripVertical aria-hidden className="h-4 w-4" />
                  </button>
                ) : (
                  <span className="h-4 w-4 shrink-0" aria-hidden />
                )}
                <span
                  aria-hidden
                  className="w-5 shrink-0 text-right text-[12px] tabular-nums text-[var(--muted-foreground)]"
                >
                  {index + 1}
                </span>
                {live ? (
                  <input
                    value={section.name}
                    aria-label={t("Section {{index}}", { index: index + 1 })}
                    onFocus={(event) => confirmTriggerRef.current = event.currentTarget}
                    onChange={(event) =>
                      setModules((current) =>
                        current.map((item, itemIndex) =>
                          itemIndex === index ? { ...item, name: event.target.value } : item,
                        ),
                      )
                    }
                    className="min-h-11 min-w-0 flex-1 rounded-md border border-transparent bg-transparent px-1.5 text-[13px] text-[var(--foreground)] outline-hidden hover:border-[var(--border)] focus:border-[var(--ring)]"
                  />
                ) : (
                  <span className="min-w-0 flex-1 px-1.5 text-[13px] text-[var(--foreground)]">
                    {section.name}
                  </span>
                )}
                {mark ? <span className="sr-only">{t(MARK_SR[mark.kind])}</span> : null}
                {learnerName !== null && live ? (
                  <Tooltip
                    label={t("Restore your version: {{name}}", { name: learnerName })}
                    className={`${ROW_ACTION_VISIBILITY} ${ROW_ACTION_HIT}`}
                  >
                    <button
                      type="button"
                      onClick={() => void withdraw(section)}
                      aria-label={t("Restore your version: {{name}}", { name: learnerName })}
                      className="inline-flex h-11 w-9 shrink-0 items-center justify-center rounded-md text-[var(--warning)] hover:bg-[var(--accent)] hover:text-[var(--foreground)]"
                    >
                      <Undo2 aria-hidden className="h-3.5 w-3.5" />
                    </button>
                  </Tooltip>
                ) : null}
                {live ? (
                  <span className="flex shrink-0 items-center">
                    <button
                      type="button"
                      disabled={modules.length <= 1}
                      onClick={() =>
                        setModules((current) => current.filter((_, itemIndex) => itemIndex !== index))
                      }
                      aria-label={t("Remove “{{name}}”", { name: section.name })}
                      className={`inline-flex h-11 w-9 items-center justify-center rounded-md text-[var(--muted-foreground)] hover:bg-[var(--accent)] disabled:invisible ${ROW_ACTION_VISIBILITY} ${ROW_ACTION_HIT}`}
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </span>
                ) : null}
                <button
                  type="button"
                  aria-expanded={open}
                  aria-controls={kpListId}
                  onClick={() => expanded.toggle(rowId)}
                  className="ml-auto inline-flex h-9 shrink-0 items-center gap-1 whitespace-nowrap rounded-md px-1.5 text-[11px] text-[var(--muted-foreground)] hover:bg-[var(--accent)] hover:text-[var(--foreground)]"
                >
                  <span>{t("{{count}} knowledge points", { count: section.knowledge_points.length })}</span>
                  <ChevronRight
                    aria-hidden
                    className={`h-3.5 w-3.5 transition-transform ${open ? "rotate-90" : ""}`}
                  />
                </button>
              </div>
              {open ? (
                <CourseDraftKpList
                  id={kpListId}
                  points={section.knowledge_points}
                  marks={
                    pointMarks
                      ? new Map(pointMarks.map((point) => [point.id, point]))
                      : undefined
                  }
                  canDoOverlay={canDoOverlay}
                />
              ) : null}
            </li>
          );
        });

  const checkRow = (candidate: CourseDraftCandidate, icon: ReactNode, detail?: string) => (
    <li key={candidate.id}>
      <label className="flex min-h-11 items-center gap-2 rounded-lg px-2 py-1.5 text-[13px] hover:bg-[var(--accent)]">
        <input
          type="checkbox"
          checked={checked[candidate.id] ?? candidate.checked}
          disabled={!live}
          onChange={(event) =>
            setChecked((current) => ({ ...current, [candidate.id]: event.target.checked }))
          }
          className="h-4 w-4 shrink-0 accent-[var(--primary)]"
        />
        {icon}
        <span className="min-w-0 flex-1 truncate">{candidate.title}</span>
        {detail ? (
          <span className="shrink-0 text-[11px] text-[var(--muted-foreground)]">{detail}</span>
        ) : null}
        {candidate.recommended && candidate.group !== "upload" ? (
          <span className="shrink-0 rounded-full bg-[var(--primary)]/10 px-1.5 py-0.5 text-[10.5px] text-[var(--primary)]">
            {t("Recommended")}
          </span>
        ) : null}
      </label>
    </li>
  );

  const removableRow = ({
    rowKey,
    icon,
    title,
    onRemove,
    detail,
    recommended = false,
    unavailable = false,
    unavailableLabel = "",
  }: {
    rowKey: string;
    icon: ReactNode;
    title: string;
    onRemove: () => void;
    detail?: string;
    recommended?: boolean;
    unavailable?: boolean;
    unavailableLabel?: string;
  }) => (
    <li
      key={rowKey}
      className="flex min-h-11 items-center gap-2 rounded-lg px-2 py-1.5 text-[13px]"
    >
      {icon}
      <span
        className={cn(
          "min-w-0 flex-1 truncate",
          unavailable && "text-[var(--muted-foreground)] line-through",
        )}
      >
        {title}
      </span>
      {detail ? (
        <span className="shrink-0 text-[11px] text-[var(--muted-foreground)]">{detail}</span>
      ) : null}
      {unavailableLabel ? (
        <span className="shrink-0 text-[11px] text-[var(--muted-foreground)]">
          {unavailableLabel}
        </span>
      ) : null}
      {recommended ? (
        <span className="shrink-0 rounded-full bg-[var(--primary)]/10 px-1.5 py-0.5 text-[10.5px] text-[var(--primary)]">
          {t("Recommended")}
        </span>
      ) : null}
      {live ? (
        <button
          type="button"
          aria-label={t("Remove “{{name}}”", { name: title })}
          onClick={onRemove}
          className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-md text-[var(--muted-foreground)] hover:bg-[var(--muted)] focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      ) : null}
    </li>
  );

  const sameBookLibrary = (
    aKbId: string | undefined,
    aKbName: string | undefined,
    bKbId: string | undefined,
    bKbName: string | undefined,
  ) => {
    const aId = aKbId || "";
    const bId = bKbId || "";
    if (hasKbPrefix(aId) && hasKbPrefix(bId)) return aId === bId;
    return stripKbPrefix(aId || aKbName || "") === stripKbPrefix(bId || bKbName || "");
  };

  const findLibraryBook = (
    kbId: string | undefined,
    kbName: string | undefined,
    documentKey: string,
  ) =>
    documentKey
      ? libraryBooks.find(
          (book) =>
            book.document_key === documentKey &&
            sameBookLibrary(book.kb_id, book.kb_name, kbId, kbName),
        )
      : undefined;

  const textbookAuthorsLabel = (source: {
    kb_id?: string;
    kb_name?: string;
    document_key: string;
    authors?: string[];
    authors_et_al?: boolean;
  }) => {
    const own = formatAuthors(source.authors, source.authors_et_al, t);
    if (own) return own;
    const match = findLibraryBook(source.kb_id, source.kb_name, source.document_key);
    return match ? formatAuthors(match.authors, match.authors_et_al, t) : "";
  };

  const courseBookReason = (kbName: string | undefined, documentKey: string) =>
    courseBookUnavailableLabel(
      findCourseBook(draft.course?.books ?? [], { kb_name: kbName, document_key: documentKey })
        ?.unavailable_reason,
      t,
    );

  const addTextbook = (book: PickerBook) => {
    const candidate = [...textbooks, ...uploads].find(
      (item) =>
        item.source_kind === "file" &&
        item.source_id === book.document_key &&
        sameBookLibrary(item.kb_id, item.kb_name, book.kb_id, book.kb_name),
    );
    if (candidate) {
      setChecked((current) => ({ ...current, [candidate.id]: true }));
      return;
    }
    if (
      attachedBooks.some(
        (source) =>
          source.source_id === book.document_key &&
          sameBookLibrary(source.kb_id, source.kb_name, book.kb_id, book.kb_name),
      )
    ) {
      return;
    }
    setAddedBooks((current) =>
      current.some(
        (item) =>
          item.document_key === book.document_key &&
          sameBookLibrary(item.kb_id, item.kb_name, book.kb_id, book.kb_name),
      )
        ? current
        : [...current, book],
    );
  };

  const heading = (text: string) => (
    <h4 className="mb-1 mt-4 px-1.5 text-[12px] font-medium text-[var(--muted-foreground)]">
      {text}
    </h4>
  );

  const currentVersion = CourseDraftHistory.current(draft);
  const viewSnapshot = viewing
    ? (viewing.snapshot ?? snapshots.get(viewing.version))
    : undefined;

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex justify-end bg-[var(--overlay)]"
      // The backdrop is the page's outside click: it closes like × and Esc, and asks first when
      // there are unsaved changes (guideline 6.3).
      onClick={(event) => {
        if (event.target === event.currentTarget) requestClose();
      }}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="course-draft-title"
        tabIndex={-1}
        className="flex h-full w-full flex-col border-l border-[var(--border)] bg-[var(--background)] outline-hidden sm:max-w-[480px]"
      >
        <div className="flex min-h-14 items-center gap-2 border-b border-[var(--border)] px-3 py-2 sm:px-4">
          <NotebookPen className="h-4 w-4 shrink-0 text-[var(--primary)]" />
          <h2 id="course-draft-title" className="min-w-0 flex-1 truncate text-[13px] font-medium">
            {viewing
              ? `${viewing.version ? `v${viewing.version}` : ""} · ${t(
                  viewing.author === "user" ? "You" : "AI",
                )}`
              : `${t("Course draft")} · ${version ? `v${version}` : "v1"}${
                  userModified ? ` · ${t("Edited")}` : ""
                }`}
          </h2>
          {viewing ? null : headerActions}
          <button
            type="button"
            aria-label={t("Close the course draft")}
            onClick={requestClose}
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl text-[var(--muted-foreground)] hover:bg-[var(--accent)] sm:h-9 sm:w-9"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-3 py-3 sm:px-4">
          {viewing ? (
            <>
              <p
                role="status"
                className="mb-2 rounded-lg bg-[var(--muted)] px-2.5 py-1.5 text-[12px] text-[var(--muted-foreground)]"
              >
                {t("Viewing an earlier version, read-only.")}
              </p>
              {!viewSnapshot ? (
                <p
                  role="status"
                  className="flex items-center gap-2 px-1.5 py-2 text-[12px] text-[var(--muted-foreground)]"
                >
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                  {t("Loading…")}
                </p>
              ) : null}
              <h3 className="px-1.5 text-lg font-semibold">{viewSnapshot?.name ?? draft.course?.canonical_name}</h3>
              {heading(t("Learning path"))}
              <ol className="space-y-1">
                {(viewSnapshot?.outline ?? []).map((section, index) => {
                  const rowId = section.id || `v-${index}`;
                  const kpListId = `draft-version-kps-${rowId}`;
                  const open = versionExpanded.isOpen(rowId);
                  return (
                    <li key={rowId} className="rounded-lg">
                      <div className="flex min-h-11 items-center gap-2 px-1.5">
                        <span
                          aria-hidden
                          className="w-5 shrink-0 text-right text-[12px] tabular-nums text-[var(--muted-foreground)]"
                        >
                          {index + 1}
                        </span>
                        <span className="min-w-0 flex-1 text-[13px]">{section.name}</span>
                        <button
                          type="button"
                          aria-expanded={open}
                          aria-controls={kpListId}
                          onClick={() => versionExpanded.toggle(rowId)}
                          className="ml-auto inline-flex h-9 shrink-0 items-center gap-1 whitespace-nowrap rounded-md px-1.5 text-[11px] text-[var(--muted-foreground)] hover:bg-[var(--accent)] hover:text-[var(--foreground)]"
                        >
                          <span>{t("{{count}} knowledge points", { count: section.knowledge_points.length })}</span>
                          <ChevronRight
                            aria-hidden
                            className={`h-3.5 w-3.5 transition-transform ${open ? "rotate-90" : ""}`}
                          />
                        </button>
                      </div>
                      {open ? (
                        <CourseDraftKpList
                          id={kpListId}
                          points={section.knowledge_points}
                          canDoOverlay={canDoOverlay}
                        />
                      ) : null}
                    </li>
                  );
                })}
              </ol>
              {heading(t("Reference textbooks"))}
              <ul>
                {(viewSnapshot?.sources ?? [])
                  .filter((source) => source.kind !== "knowledge_base")
                  .map((source) => (
                    <li key={source.id} className="flex min-h-11 items-center gap-2 px-1.5 text-[13px]">
                      <BookOpen className="h-3.5 w-3.5 shrink-0 text-[var(--muted-foreground)]" />
                      <span className="min-w-0 flex-1 truncate">{source.label}</span>
                    </li>
                  ))}
              </ul>
              {heading(t("Knowledge bases"))}
              <ul>
                {(viewSnapshot?.sources ?? [])
                  .filter((source) => source.kind === "knowledge_base")
                  .map((source) => (
                    <li key={source.id} className="flex min-h-11 items-center gap-2 px-1.5 text-[13px]">
                      <Database className="h-3.5 w-3.5 shrink-0 text-[var(--muted-foreground)]" />
                      <span className="min-w-0 flex-1 truncate">{source.label}</span>
                    </li>
                  ))}
              </ul>
            </>
          ) : (
            <>
              <h3 className="px-1.5 text-lg font-semibold">
                {draft.course?.canonical_name ?? t("Course draft")}
              </h3>
              {stale ? (
                <div
                  role="status"
                  className="mt-2 flex items-center gap-2 rounded-lg bg-[var(--warning-surface)] px-2.5 py-1.5"
                >
                  <span className="min-w-0 flex-1 text-[12px] text-[var(--warning)]">
                    {t("A new version is available.")}
                  </span>
                  <button
                    type="button"
                    onClick={loadLatest}
                    className="inline-flex min-h-11 shrink-0 items-center rounded-lg px-2 text-[12px] font-medium text-[var(--foreground)] hover:bg-[var(--accent)] sm:min-h-8"
                  >
                    {t("Load latest")}
                  </button>
                </div>
              ) : null}
              {changeCount > 0 ? (
                <div className="mt-2 flex items-center gap-2 rounded-lg bg-[var(--muted)] px-2.5 py-1.5">
                  <span className="min-w-0 flex-1 text-[12px] text-[var(--muted-foreground)]">
                    {t("AI changed {{count}} places", { count: changeCount })}
                  </span>
                  <button
                    type="button"
                    aria-pressed={onlyChanged}
                    onClick={() => setOnlyChanged((value) => !value)}
                    className="inline-flex min-h-11 items-center rounded-lg px-2 text-[12px] font-medium text-[var(--foreground)] hover:bg-[var(--accent)] sm:min-h-8"
                  >
                    {t("Only changes")}
                  </button>
                </div>
              ) : null}

              {heading(t("Learning path"))}
              <p id="draft-reorder-help" className="sr-only">
                {t("Drag to reorder, or focus the handle and press Arrow Up or Arrow Down.")}
              </p>
              <ol className="space-y-1">{sectionRows(onlyMarked)}</ol>
              {removed.length ? (
                    <ul className="space-y-1">
                      {removed.map((section) => (
                        <li
                          key={`removed-${section.id}`}
                          className="flex min-h-11 items-center gap-2 rounded-lg bg-[var(--destructive-surface)] px-1.5"
                        >
                          <span className="h-4 w-4 shrink-0" aria-hidden />
                          <span
                            aria-hidden
                            className="w-5 shrink-0 text-right text-[12px] text-[var(--destructive)]"
                          >
                            –
                          </span>
                          <span className="min-w-0 flex-1 text-[13px] text-[var(--destructive)] line-through">
                            {section.name}
                          </span>
                          <span className="sr-only">{t("Removed")}</span>
                        </li>
                      ))}
                    </ul>
              ) : null}
              {live && !onlyMarked ? (
                    <form
                      className="mt-2 flex items-center gap-2 px-1.5"
                      onSubmit={(event) => {
                        event.preventDefault();
                        const name = newName.trim();
                        if (name.length < 2) return;
                        setModules((current) => [...current, newSection(name)]);
                        setNewName("");
                      }}
                    >
                      <input
                        value={newName}
                        maxLength={200}
                        onChange={(event) => setNewName(event.target.value)}
                        placeholder={t("Add a section, then press Enter")}
                        aria-label={t("Add a section")}
                        className="min-h-11 min-w-0 flex-1 rounded-lg border border-[var(--border)] bg-[var(--background)] px-2.5 text-[12.5px] outline-hidden focus:border-[var(--ring)] sm:min-h-9"
                      />
                      <button
                        type="submit"
                        disabled={newName.trim().length < 2}
                        className="inline-flex h-11 items-center gap-1 rounded-lg px-2.5 text-[12px] hover:bg-[var(--accent)] disabled:opacity-40 sm:h-9"
                      >
                        <Plus className="h-3.5 w-3.5" />
                        {t("Add")}
                      </button>
                    </form>
              ) : null}

              {!onlyMarked ? (
                    <>
                      {heading(t("Reference textbooks"))}
                      {listedTextbooks.length || attachedBooks.length || addedBooks.length ? (
                        <ul>
                          {listedTextbooks.map((candidate) => {
                            const attached = draft.attached.find(
                              (source) => source.candidate_id === candidate.id,
                            );
                            const unavailable = attached?.available === false;
                            return removableRow({
                              rowKey: candidate.id,
                              icon: (
                                <BookOpen className="h-3.5 w-3.5 shrink-0 text-[var(--muted-foreground)]" />
                              ),
                              title: candidate.title,
                              detail:
                                textbookAuthorsLabel({
                                  kb_id: candidate.kb_id,
                                  kb_name: candidate.kb_name,
                                  document_key: candidate.source_id,
                                  authors: candidate.authors,
                                  authors_et_al: candidate.authors_et_al,
                                }) || undefined,
                              unavailable,
                              unavailableLabel: unavailable
                                ? courseBookReason(candidate.kb_name, candidate.source_id) || t("Unavailable")
                                : "",
                              recommended: Boolean(
                                candidate.recommended && candidate.group !== "upload",
                              ),
                              onRemove: () =>
                                setChecked((current) => ({ ...current, [candidate.id]: false })),
                            });
                          })}
                          {attachedBooks.map((source) =>
                            removableRow({
                              rowKey: `attached-${source.id}`,
                              icon: (
                                <BookOpen className="h-3.5 w-3.5 shrink-0 text-[var(--muted-foreground)]" />
                              ),
                              title: source.label,
                              detail:
                                textbookAuthorsLabel({
                                  kb_id: source.kb_id,
                                  kb_name: source.kb_name,
                                  document_key: source.source_id,
                                  authors: source.authors,
                                  authors_et_al: source.authors_et_al,
                                }) || undefined,
                              unavailable: !source.available,
                              unavailableLabel: !source.available
                                ? courseBookReason(source.kb_name, source.source_id) || t("Unavailable")
                                : "",
                              onRemove: () =>
                                setRemovedSources((current) => [...current, source.id]),
                            }),
                          )}
                          {addedBooks.map((book) => {
                            const key = bookKey(book);
                            return removableRow({
                              rowKey: `added-${key}`,
                              icon: (
                                <BookOpen className="h-3.5 w-3.5 shrink-0 text-[var(--muted-foreground)]" />
                              ),
                              title: book.title,
                              detail: formatAuthors(book.authors, book.authors_et_al, t) || undefined,
                              onRemove: () =>
                                setAddedBooks((current) =>
                                  current.filter((item) => bookKey(item) !== key),
                                ),
                            });
                          })}
                        </ul>
                      ) : (
                        <p className="px-2 text-[12px] text-[var(--muted-foreground)]">
                          {!booksLoaded || booksError || textbooks.length || libraryBooks.length
                            ? t("No textbooks selected yet.")
                            : t("No reference textbooks in your libraries yet.")}
                        </p>
                      )}
                      {live ? (
                        <div className="mt-1 px-1.5">
                          <button
                            type="button"
                            aria-expanded={bookPickerOpen}
                            onClick={() => setBookPickerOpen((open) => !open)}
                            className="inline-flex h-11 items-center gap-1 rounded-lg px-2.5 text-[12px] hover:bg-[var(--accent)] focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--ring)] sm:h-9"
                          >
                            <Plus className="h-3.5 w-3.5" />
                            {t("Add textbook")}
                          </button>
                          {bookPickerOpen ? (
                            <div className="mt-1">
                              <BookPicker
                                books={libraryBooks}
                                label={t("Choose a book")}
                                loading={booksLoading}
                                error={booksError}
                                exclude={listedBookKeys}
                                onPick={addTextbook}
                                onClose={() => setBookPickerOpen(false)}
                              />
                            </div>
                          ) : null}
                        </div>
                      ) : null}
                      {libraries.length ? (
                        <>
                          {heading(t("Knowledge bases"))}
                          {listedLibraries.length ? (
                            <ul>
                              {listedLibraries.map((candidate) =>
                                removableRow({
                                  rowKey: candidate.id,
                                  icon: (
                                    <Database className="h-3.5 w-3.5 shrink-0 text-[var(--muted-foreground)]" />
                                  ),
                                  title: candidate.title,
                                  detail: t(GROUP_LABELS[candidate.group] ?? "Other"),
                                  recommended: Boolean(
                                    candidate.recommended && candidate.group !== "upload",
                                  ),
                                  onRemove: () =>
                                    setChecked((current) => ({ ...current, [candidate.id]: false })),
                                }),
                              )}
                            </ul>
                          ) : (
                            <p className="px-2 text-[12px] text-[var(--muted-foreground)]">
                              {t("No knowledge bases selected yet.")}
                            </p>
                          )}
                          {live ? (
                            <div className="mt-1 px-1.5">
                              <button
                                type="button"
                                aria-expanded={kbPickerOpen}
                                onClick={() => setKbPickerOpen((open) => !open)}
                                className="inline-flex h-11 items-center gap-1 rounded-lg px-2.5 text-[12px] hover:bg-[var(--accent)] focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--ring)] sm:h-9"
                              >
                                <Plus className="h-3.5 w-3.5" />
                                {t("Add knowledge base")}
                              </button>
                              {kbPickerOpen ? (
                                <div className="mt-1">
                                  <KnowledgeBasePicker
                                    candidates={libraries}
                                    excludeIds={listedLibraryIds}
                                    onPick={(candidate) =>
                                      setChecked((current) => ({ ...current, [candidate.id]: true }))
                                    }
                                    onClose={() => setKbPickerOpen(false)}
                                  />
                                </div>
                              ) : null}
                            </div>
                          ) : null}
                        </>
                      ) : null}
                      {uploads.length ? (
                        <>
                          {heading(t("My uploads"))}
                          <p className="px-2 text-[11.5px] text-[var(--muted-foreground)]">
                            {t("Your uploads are only used once you check them.")}
                          </p>
                          <ul>
                            {uploads.map((candidate) =>
                              checkRow(
                                candidate,
                                <FileText className="h-3.5 w-3.5 shrink-0 text-[var(--muted-foreground)]" />,
                              ),
                            )}
                          </ul>
                        </>
                      ) : null}
                      {others.length ? (
                        <>
                          {heading(t("Other materials"))}
                          <ul>
                            {others.map((source) => (
                              <li
                                key={source.id}
                                className="flex min-h-11 items-center gap-2 rounded-lg px-2 py-1.5 text-[13px] hover:bg-[var(--accent)]"
                              >
                                <FileText className="h-3.5 w-3.5 shrink-0 text-[var(--muted-foreground)]" />
                                <span
                                  className={`min-w-0 flex-1 truncate ${
                                    source.available ? "" : "text-[var(--muted-foreground)] line-through"
                                  }`}
                                >
                                  {source.label}
                                  {source.kind === "book" ? ` · ${t("Removed material")}` : ""}
                                </span>
                                {live ? (
                                  <button
                                    type="button"
                                    aria-label={t("Remove “{{name}}”", { name: source.label })}
                                    onClick={() =>
                                      setRemovedSources((current) => [...current, source.id])
                                    }
                                    className="inline-flex h-11 w-9 items-center justify-center rounded-md text-[var(--muted-foreground)] hover:bg-[var(--muted)]"
                                  >
                                    <X className="h-3.5 w-3.5" />
                                  </button>
                                ) : null}
                              </li>
                            ))}
                          </ul>
                        </>
                      ) : null}
                    </>
              ) : null}

              {error ? (
                <p
                  role="alert"
                  className="mt-3 flex items-center gap-1.5 px-1.5 text-[12px] text-[var(--destructive)]"
                >
                  <AlertCircle className="h-3.5 w-3.5" />
                  {error}
                </p>
              ) : null}
            </>
          )}
        </div>

        <div className="flex min-h-14 items-center gap-2 border-t border-[var(--border)] px-3 py-2 sm:px-4">
          {viewing ? (
            <>
              <button
                type="button"
                onClick={() => setViewing(null)}
                className="inline-flex h-11 items-center rounded-xl px-3 text-[13px] text-[var(--muted-foreground)] hover:bg-[var(--accent)] sm:h-9"
              >
                {t("Back to the current version")}
              </button>
              <span className="flex-1" />
              {viewing.version === currentVersion?.version ? null : (
                <button
                  type="button"
                  onClick={(event) => {
                    if (viewing) requestRestore(viewing, event.currentTarget);
                  }}
                  className="inline-flex h-11 items-center gap-1.5 rounded-xl bg-[var(--primary)] px-3.5 text-[13px] font-medium text-[var(--primary-foreground)] sm:h-9"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  {t("Restore this version")}
                </button>
              )}
            </>
          ) : (
            <>
              <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--muted-foreground)]">
                {t("{{sections}} sections · {{books}} textbooks · {{libraries}} knowledge bases", {
                  sections: draft.outline.length,
                  books:
                    selectedCandidateCount(textbooks, checked) +
                    attachedBooks.length +
                    addedBooks.length,
                  libraries: selectedCandidateCount(libraries, checked),
                })}
              </span>
              {working || busy ? (
                <Loader2 className="h-4 w-4 shrink-0 animate-spin text-[var(--muted-foreground)]" />
              ) : dirty ? (
                <button
                  type="button"
                  disabled={streaming}
                  onClick={() => void save()}
                  className="inline-flex h-11 shrink-0 items-center rounded-xl bg-[var(--secondary)] px-3.5 text-[13px] font-medium text-[var(--foreground)] hover:bg-[var(--accent)] disabled:opacity-40 sm:h-9"
                >
                  {t("Save changes to the draft")}
                </button>
              ) : null}
            </>
          )}
        </div>
      </div>

      {historyOpen ? (
        <VersionDialog
          versions={CourseDraftHistory.versions(draft)}
          current={currentVersion}
          locale={i18n.language}
          onClose={() => setHistoryOpen(false)}
          onView={(version) => {
            setHistoryOpen(false);
            setViewing(version);
          }}
          onRestore={requestRestore}
        />
      ) : null}

      {confirm === "abandon" ? (
        <ConfirmDialog
          title={t("Abandon planning?")}
          description={t("The course will not be created and the draft will be removed. This conversation stays.")}
          confirmLabel={t("Abandon planning")}
          cancelLabel={t("Cancel")}
          destructive
          busy={working}
          returnFocusRef={confirmTriggerRef}
          onConfirm={() => void abandon()}
          onClose={() => setConfirm(null)}
        />
      ) : null}
      {confirm === "discard" ? (
        <ConfirmDialog
          title={t("Discard changes?")}
          description={t("Unsaved changes will be lost.")}
          confirmLabel={t("Discard")}
          cancelLabel={t("Cancel")}
          destructive
          busy={false}
          returnFocusRef={confirmTriggerRef}
          onConfirm={() => {
            setConfirm(null);
            onClose();
          }}
          onClose={() => setConfirm(null)}
        />
      ) : null}
      {confirm === "restore" && restoreTarget ? (
        <ConfirmDialog
          title={t("Restore this version?")}
          description={t("The current draft will be replaced with v{{version}}. The restore is saved as a new version.", {
            version: restoreTarget.version,
          })}
          confirmLabel={t("Restore")}
          cancelLabel={t("Cancel")}
          busy={working}
          returnFocusRef={confirmTriggerRef}
          onConfirm={() => void restore()}
          onClose={() => {
            setConfirm(null);
            setRestoreTarget(null);
          }}
        />
      ) : null}
    </div>,
    document.body,
  );
}

/**
 * The version list: one line per version, current marked, restore only on hover/focus and never on
 * the current version. No descriptions and no "done" button — the header × closes it.
 */
function VersionDialog({
  versions,
  current,
  locale,
  onClose,
  onView,
  onRestore,
}: {
  versions: CourseDraftVersion[];
  current: CourseDraftVersion | null;
  locale: string;
  onClose: () => void;
  onView: (version: CourseDraftVersion) => void;
  onRestore: (version: CourseDraftVersion, trigger: HTMLElement) => void;
}) {
  const { t } = useTranslation();
  const dialogRef = useRef<HTMLDivElement>(null);
  // The caller passes a fresh callback each render; keeping it in a ref means the mount effect
  // (initial focus + Escape) still runs once per opening instead of on every parent render.
  const closeRef = useRef(onClose);
  useEffect(() => {
    closeRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const frame = requestAnimationFrame(() => {
      dialogRef.current
        ?.querySelector<HTMLElement>('[role="menuitem"], button')
        ?.focus();
    });
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        closeRef.current();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("keydown", onKeyDown);
      if (previous && document.contains(previous)) previous.focus();
    };
  }, []);

  return createPortal(
    <div className="fixed inset-0 z-[55] flex items-center justify-center bg-[var(--overlay)] p-4">
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="draft-versions-title"
        className="w-full max-w-md rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 shadow-2xl"
      >
        <div className="flex items-center gap-2">
          <NotebookPen className="h-4 w-4 text-[var(--primary)]" />
          <h2 id="draft-versions-title" className="min-w-0 flex-1 text-sm font-semibold">
            {t("Version history")}
          </h2>
          <button
            type="button"
            aria-label={t("Close")}
            onClick={onClose}
            className="inline-flex h-11 w-11 items-center justify-center rounded-lg text-[var(--muted-foreground)] hover:bg-[var(--accent)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        {versions.length ? (
          <ul className="mt-2">
            {[...versions].reverse().map((version) => {
              const isCurrent = current?.version === version.version;
              return (
                <li
                  key={version.version}
                  className="group flex min-h-11 items-center gap-1 rounded-lg hover:bg-[var(--accent)]"
                >
                  <button
                    type="button"
                    onClick={() => onView(version)}
                    aria-label={t("View v{{version}}, {{author}}, {{time}}{{current}}", {
                      version: version.version,
                      author: t(version.author === "user" ? "You" : "AI"),
                      time: clock(version.created_at, locale),
                      current: isCurrent ? `, ${t("current version")}` : "",
                    })}
                    className="flex min-h-11 min-w-0 flex-1 items-center gap-2 rounded-lg px-2 text-left"
                  >
                    <span className="truncate text-[13px]">
                      v{version.version} · {t(version.author === "user" ? "You" : "AI")} ·{" "}
                      {clock(version.created_at, locale)}
                    </span>
                    {isCurrent ? (
                      <span className="shrink-0 rounded-full bg-[var(--primary)]/10 px-1.5 py-0.5 text-[10.5px] text-[var(--primary)]">
                        {t("Current")}
                      </span>
                    ) : null}
                  </button>
                  {isCurrent ? null : (
                    <button
                      type="button"
                      onClick={(event) => onRestore(version, event.currentTarget)}
                      className="pointer-events-none mr-1 inline-flex h-11 shrink-0 items-center rounded-lg px-2 text-[12px] font-medium text-[var(--primary)] opacity-0 hover:underline focus-visible:pointer-events-auto focus-visible:opacity-100 group-hover:pointer-events-auto group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:pointer-events-auto [@media(hover:none)]:opacity-100"
                    >
                      {t("Restore")}
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="mt-2 px-2 text-[12px] text-[var(--muted-foreground)]">
            {t("No versions yet.")}
          </p>
        )}
      </div>
    </div>,
    document.body,
  );
}

/**
 * Search-first picker for course-draft knowledge bases, styled to match BookPicker.
 */
function KnowledgeBasePicker({
  candidates,
  excludeIds,
  onPick,
  onClose,
}: {
  candidates: CourseDraftCandidate[];
  excludeIds: string[];
  onPick: (candidate: CourseDraftCandidate) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const listId = useId();
  const label = t("Choose a knowledge base");
  const excludedSet = useMemo(() => new Set(excludeIds), [excludeIds]);
  const q = query.trim().toLowerCase();
  const shown = candidates.filter((candidate) => {
    if (excludedSet.has(candidate.id)) return false;
    if (!q) return true;
    const groupLabel = t(GROUP_LABELS[candidate.group] ?? "Other");
    return `${candidate.title} ${candidate.kb_name} ${groupLabel}`.toLowerCase().includes(q);
  });

  const current = shown.length ? Math.min(active, shown.length - 1) : -1;
  const optionId = (index: number) => `${listId}-option-${index}`;

  useEffect(() => {
    if (current >= 0) {
      document.getElementById(`${listId}-option-${current}`)?.scrollIntoView?.({ block: "nearest" });
    }
  }, [current, listId]);

  return (
    <div
      role="group"
      aria-label={label}
      className="min-w-0 max-w-full rounded-xl border border-border bg-card p-2"
      data-testid="kb-picker"
    >
      <div className="flex items-center gap-2">
        <label className="flex min-h-11 min-w-0 flex-1 items-center gap-2 rounded-lg border border-border bg-background px-3 focus-within:ring-2 focus-within:ring-ring">
          <Search aria-hidden size={16} className="shrink-0 text-muted-foreground" />
          <input
            autoFocus
            type="text"
            role="combobox"
            aria-expanded="true"
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={current >= 0 ? optionId(current) : undefined}
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setActive(0);
            }}
            onKeyDown={(event) => {
              if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                if (!shown.length) return;
                const step = event.key === "ArrowDown" ? 1 : -1;
                setActive((current + step + shown.length) % shown.length);
              }
              if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                event.preventDefault();
                if (current >= 0) onPick(shown[current]);
              }
              if (event.key === "Escape") {
                event.stopPropagation();
                onClose();
              }
            }}
            placeholder={t("Search knowledge bases…")}
            aria-label={label}
            autoComplete="off"
            className="h-9 min-w-0 flex-1 bg-transparent text-sm text-foreground outline-hidden placeholder:text-muted-foreground"
          />
        </label>
        <button
          type="button"
          onClick={onClose}
          aria-label={t("Close")}
          className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
        >
          <X aria-hidden size={16} />
        </button>
      </div>

      <div className="mt-2 max-h-72 overflow-y-auto" data-testid="kb-picker-results">
        {shown.length === 0 ? (
          <p className="px-2 py-3 text-sm text-muted-foreground">
            {candidates.length === 0 ? t("No knowledge bases yet") : t("No matching knowledge bases")}
          </p>
        ) : (
          <ul role="listbox" id={listId} aria-label={label}>
            {shown.map((candidate, index) => {
              const meta = [
                t(GROUP_LABELS[candidate.group] ?? "Other"),
                candidate.recommended ? t("Recommended") : "",
              ]
                .filter(Boolean)
                .join(" · ");
              return (
                <li
                  key={candidate.id}
                  id={optionId(index)}
                  role="option"
                  aria-selected={index === current}
                  onClick={() => onPick(candidate)}
                  onMouseEnter={() => setActive(index)}
                  className={cn(
                    "flex min-h-11 cursor-pointer flex-col justify-center rounded-lg px-2 py-2",
                    index === current && "bg-muted",
                  )}
                >
                  <span className="break-words text-sm text-foreground">{candidate.title}</span>
                  {meta ? <span className="text-xs text-muted-foreground">{meta}</span> : null}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
