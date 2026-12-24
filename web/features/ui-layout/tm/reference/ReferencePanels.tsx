// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { Loader2, Search, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { SelectedHistorySession } from "@/components/chat/HistorySessionPicker";
import type { SelectedQuestionEntry } from "@/components/chat/QuestionBankPicker";
import { useResourceReuse } from "@/components/chat/home/ResourceReuse";
import { useDevice } from "@/hooks/useDevice";
import {
  listNotebookEntries,
  listQuestionBankMaterials,
  type NotebookEntry,
  type QuestionBankMaterial,
} from "@/lib/notebook-api";
import type { ResourceKind } from "@/lib/resource-reuse";
import { listSessions, searchSessions, type SessionSummary } from "@/lib/session-api";
import { displaySessionTitle } from "@/lib/session-title";

/**
 * The ＋ menu's three reference panels (refer to a past chat, a notebook, the
 * question bank), Gradus layout. One structure: title and close, search, the
 * question bank's filters, the list, and a footer with "include every turn"
 * and the apply button. On a wide screen the panel opens above the composer at
 * a fixed size, so nothing it shows can resize it; on a phone it is a bottom
 * sheet. Closing keeps the selection (the panel stays mounted), so a click
 * outside or Escape never throws a choice away.
 */

const PANEL_WIDTH = 440;
const PANEL_HEIGHT = 520;
const MARGIN = 16;
const SEARCH_DEBOUNCE_MS = 250;

type Placement = { left: number; width: number; height: number; top?: number; bottom?: number };

function ReferencePanel({
  open,
  onClose,
  title,
  anchorRef,
  search,
  onSearch,
  filters,
  loading,
  empty,
  children,
  selectedCount,
  onApply,
  reuseKind,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  anchorRef: RefObject<HTMLElement | null>;
  search: string;
  onSearch: (value: string) => void;
  filters?: ReactNode;
  loading: boolean;
  /** Shown in place of the list when it has nothing (same size as the list). */
  empty: string | null;
  children: ReactNode;
  selectedCount: number;
  onApply: () => void;
  reuseKind: ResourceKind;
}) {
  const { t } = useTranslation();
  const { isMobile } = useDevice();
  const reuse = useResourceReuse();
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  const [placement, setPlacement] = useState<Placement | null>(null);

  useLayoutEffect(() => {
    // Placed on every opening (before paint); a closed panel renders nothing.
    if (!open || isMobile) return;
    const place = () => {
      const anchor = anchorRef.current;
      const box = (anchor?.querySelector<HTMLElement>(".dt-composer-surface") ?? anchor)?.getBoundingClientRect();
      if (!box) return;
      const width = Math.min(PANEL_WIDTH, window.innerWidth - 2 * MARGIN);
      const left = Math.max(MARGIN, Math.min(box.left, window.innerWidth - width - MARGIN));
      const above = box.top - 2 * MARGIN;
      const below = window.innerHeight - box.bottom - 2 * MARGIN;
      const height = Math.max(240, Math.min(PANEL_HEIGHT, Math.max(above, below)));
      setPlacement(
        above >= height || above >= below
          ? { left, width, height, bottom: window.innerHeight - box.top + 8 }
          : { left, width, height, top: box.bottom + 8 },
      );
    };
    place();
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [anchorRef, isMobile, open]);

  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  });
  const ready = open && (isMobile || placement !== null);

  useEffect(() => {
    if (!open) return;
    const anchor = anchorRef.current;
    returnFocus.current = document.activeElement as HTMLElement | null;
    const keys = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onCloseRef.current();
      }
    };
    const outside = (event: PointerEvent) => {
      if (!panelRef.current?.contains(event.target as Node)) onCloseRef.current();
    };
    document.addEventListener("keydown", keys, true);
    document.addEventListener("pointerdown", outside);
    return () => {
      document.removeEventListener("keydown", keys, true);
      document.removeEventListener("pointerdown", outside);
      // Back where the learner was; the ＋ menu item that opened the panel is
      // gone by now, so the composer's text box takes it instead.
      const back = returnFocus.current?.isConnected ? returnFocus.current : anchor?.querySelector("textarea");
      back?.focus?.();
    };
  }, [anchorRef, open]);

  // Once placed, the search field takes focus.
  useEffect(() => {
    if (ready) searchRef.current?.focus();
  }, [ready]);

  if (!open || typeof document === "undefined") return null;
  if (!isMobile && !placement) return null;

  const style = isMobile || !placement
    ? undefined
    : { left: placement.left, width: placement.width, height: placement.height, top: placement.top, bottom: placement.bottom };

  const panel = (
    <div
      ref={panelRef}
      role="dialog"
      aria-labelledby={titleId}
      className={`tm-ref${isMobile ? " is-sheet" : ""}`}
      style={style}
    >
      <div className="tm-ref-head">
        <h2 id={titleId} className="tm-ref-title">
          {title}
        </h2>
        <button type="button" className="tm-icon-button" aria-label={t("shell.ref.close")} onClick={onClose}>
          <X size={16} strokeWidth={1.8} aria-hidden />
        </button>
      </div>
      <label className="tm-ref-search">
        <Search size={15} strokeWidth={1.8} aria-hidden />
        <input
          ref={searchRef}
          type="search"
          value={search}
          onChange={(event) => onSearch(event.target.value)}
          placeholder={t("shell.ref.search")}
          aria-label={t("shell.ref.search")}
        />
      </label>
      {filters ? <div className="tm-ref-filters">{filters}</div> : null}
      <div className="tm-ref-list" aria-busy={loading || undefined}>
        {loading ? (
          <div className="tm-ref-empty">
            <Loader2 size={16} className="animate-spin" aria-hidden />
            <span>{t("shell.ref.loading")}</span>
          </div>
        ) : empty ? (
          <div className="tm-ref-empty">{empty}</div>
        ) : (
          children
        )}
      </div>
      <div className="tm-ref-foot">
        {reuse ? (
          <label className="tm-ref-reuse">
            <input
              type="checkbox"
              checked={reuse.policy[reuseKind]}
              onChange={(event) => reuse.setEveryTurn(reuseKind, event.target.checked)}
            />
            <span>{t("shell.ref.everyTurn")}</span>
          </label>
        ) : null}
        <button
          type="button"
          className="tm-ref-apply"
          aria-disabled={selectedCount === 0 || undefined}
          onClick={() => {
            if (selectedCount > 0) onApply();
          }}
        >
          {selectedCount > 0 ? t("shell.ref.apply", { count: selectedCount }) : t("shell.ref.applyNone")}
        </button>
      </div>
    </div>
  );

  return createPortal(
    isMobile ? (
      <>
        <div className="tm-sheet-scrim" aria-hidden onClick={onClose} />
        {panel}
      </>
    ) : (
      panel
    ),
    document.body,
  );
}

/** One selectable row: a native checkbox, a title and one line of detail. */
function ReferenceRow({
  checked,
  onToggle,
  title,
  detail,
  clamp = false,
}: {
  checked: boolean;
  onToggle: () => void;
  title: string;
  detail: ReactNode;
  /** Two lines of title (a question), instead of one. */
  clamp?: boolean;
}) {
  return (
    <label className="tm-ref-row">
      <input type="checkbox" checked={checked} onChange={onToggle} />
      <span className="tm-ref-row-text">
        <span className={clamp ? "tm-ref-row-title is-clamped" : "tm-ref-row-title"}>{title}</span>
        <span className="tm-ref-row-detail">{detail}</span>
      </span>
    </label>
  );
}

function useDate() {
  const { i18n } = useTranslation();
  const format = useMemo(
    () => new Intl.DateTimeFormat(i18n.language || undefined, { month: "short", day: "numeric" }),
    [i18n.language],
  );
  return useCallback((seconds?: number) => (seconds && seconds > 0 ? format.format(new Date(seconds * 1000)) : ""), [format]);
}

const joinDetail = (...parts: Array<string | null | undefined | false>) => parts.filter(Boolean).join(" · ");

/** Refer to earlier chats: one column (no preview pane, whose content resized the panel). */
export function HistoryReferencePanel({
  open,
  onClose,
  onApply,
  anchorRef,
  currentSessionId,
}: {
  open: boolean;
  onClose: () => void;
  onApply: (sessions: SelectedHistorySession[]) => void;
  anchorRef: RefObject<HTMLElement | null>;
  currentSessionId?: string | null;
}) {
  const { t } = useTranslation();
  const date = useDate();
  const [query, setQuery] = useState("");
  const [sessions, setSessions] = useState<SessionSummary[] | null>(null);
  const [found, setFound] = useState<SessionSummary[] | null>(null);
  const [selected, setSelected] = useState<Map<string, SelectedHistorySession>>(() => new Map());

  useEffect(() => {
    if (!open) return;
    let alive = true;
    listSessions(200, 0, { force: true })
      .then((list) => alive && setSessions(list))
      .catch(() => alive && setSessions([]));
    return () => {
      alive = false;
    };
  }, [open]);

  const term = query.trim();
  useEffect(() => {
    if (!open || !term) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      searchSessions(term, 50, 0, controller.signal)
        .then((page) => setFound(page.sessions))
        .catch(() => {
          if (!controller.signal.aborted) setFound([]);
        });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [open, term]);

  const id = (session: SessionSummary) => session.session_id || session.id;
  const rows = (term ? found : sessions)?.filter((session) => id(session) !== currentSessionId) ?? null;
  const placeholder = t("New chat");

  return (
    <ReferencePanel
      open={open}
      onClose={onClose}
      title={t("shell.composer.referChat")}
      anchorRef={anchorRef}
      search={query}
      onSearch={(value) => {
        setQuery(value);
        setFound(null);
      }}
      loading={rows === null}
      empty={rows && rows.length === 0 ? t(term ? "shell.ref.noMatch" : "shell.ref.noChats") : null}
      selectedCount={selected.size}
      reuseKind="chat_history"
      onApply={() => {
        onApply([...selected.values()]);
        setSelected(new Map());
        onClose();
      }}
    >
      {rows?.map((session) => {
        const key = id(session);
        const title = displaySessionTitle(session.title, placeholder);
        return (
          <ReferenceRow
            key={key}
            checked={selected.has(key)}
            onToggle={() =>
              setSelected((previous) => {
                const next = new Map(previous);
                if (next.has(key)) next.delete(key);
                else next.set(key, { sessionId: key, title });
                return next;
              })
            }
            title={title}
            detail={joinDetail(
              session.message_count ? t("shell.ref.messageCount", { count: session.message_count }) : "",
              date(session.updated_at),
            )}
          />
        );
      })}
    </ReferencePanel>
  );
}

type QuestionFilter = "all" | "wrong";
const QUESTION_FILTERS: readonly { value: QuestionFilter; label: string }[] = [
  { value: "all", label: "shell.ref.filterAll" },
  { value: "wrong", label: "shell.ref.filterWrong" },
];

/** Refer to question bank entries: all / wrong, and by material; the list keeps its size. */
export function QuestionBankReferencePanel({
  open,
  onClose,
  onApply,
  anchorRef,
  initialSelected = [],
}: {
  open: boolean;
  onClose: () => void;
  onApply: (entries: SelectedQuestionEntry[]) => void;
  anchorRef: RefObject<HTMLElement | null>;
  initialSelected?: readonly SelectedQuestionEntry[];
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<QuestionFilter>("all");
  const [materialId, setMaterialId] = useState("");
  const [materials, setMaterials] = useState<QuestionBankMaterial[]>([]);
  const [entries, setEntries] = useState<{ key: string; items: NotebookEntry[] } | null>(null);
  // What is ticked here and not yet applied; the composer already holds
  // `initialSelected`, which an apply keeps.
  const [selected, setSelected] = useState<Map<number, SelectedQuestionEntry>>(() => new Map());

  useEffect(() => {
    if (!open) return;
    let alive = true;
    listQuestionBankMaterials()
      .then((list) => alive && setMaterials(list))
      .catch(() => alive && setMaterials([]));
    return () => {
      alive = false;
    };
  }, [open]);

  const requestKey = `${filter}:${materialId}`;
  useEffect(() => {
    if (!open) return;
    let alive = true;
    void (async () => {
      const items: NotebookEntry[] = [];
      try {
        let total = 0;
        do {
          const page = await listNotebookEntries({
            is_correct: filter === "wrong" ? false : undefined,
            material_id: materialId || undefined,
            limit: 200,
            offset: items.length,
          });
          items.push(...page.items);
          total = page.total;
          if (!page.items.length) break;
        } while (items.length < total && alive);
      } catch {
        // An unreadable bank lists as empty.
      }
      if (alive) setEntries({ key: requestKey, items });
    })();
    return () => {
      alive = false;
    };
  }, [filter, materialId, open, requestKey]);

  const term = query.trim().toLowerCase();
  const current = entries && entries.key === requestKey ? entries.items : null;
  const rows = current?.filter((entry) =>
    !term ||
    String(entry.question || "").toLowerCase().includes(term) ||
    String(entry.material_title || entry.session_title || "").toLowerCase().includes(term),
  ) ?? null;
  const emptyKey = term
    ? "shell.ref.noMatch"
    : filter === "wrong"
        ? "shell.ref.noWrong"
        : "shell.ref.noQuestions";

  return (
    <ReferencePanel
      open={open}
      onClose={onClose}
      title={t("shell.composer.referQuestionBank")}
      anchorRef={anchorRef}
      search={query}
      onSearch={setQuery}
      filters={
        <>
          <div role="radiogroup" aria-label={t("shell.ref.filter")} className="tm-segmented">
            {QUESTION_FILTERS.map((item) => (
              <button
                key={item.value}
                type="button"
                role="radio"
                aria-checked={filter === item.value}
                onClick={() => setFilter(item.value)}
              >
                {t(item.label)}
              </button>
            ))}
          </div>
          {materials.length > 0 ? (
            <select
              className="tm-ref-select"
              value={materialId}
              aria-label={t("shell.ref.material")}
              onChange={(event) => setMaterialId(event.target.value)}
            >
              <option value="">{t("shell.ref.allMaterials")}</option>
              {materials.map((material) => (
                <option key={`${material.source}:${material.material_id}`} value={material.material_id}>
                  {material.material_title}
                </option>
              ))}
            </select>
          ) : null}
        </>
      }
      loading={rows === null}
      empty={rows && rows.length === 0 ? t(emptyKey) : null}
      selectedCount={selected.size}
      reuseKind="question_bank"
      onApply={() => {
        const merged = new Map(initialSelected.map((entry) => [entry.id, entry]));
        selected.forEach((entry, id) => merged.set(id, entry));
        onApply([...merged.values()]);
        setSelected(new Map());
        onClose();
      }}
    >
      {rows?.map((entry) => (
        <ReferenceRow
          key={entry.id}
          clamp
          checked={selected.has(entry.id)}
          onToggle={() =>
            setSelected((previous) => {
              const next = new Map(previous);
              if (next.has(entry.id)) next.delete(entry.id);
              else
                next.set(entry.id, {
                  id: entry.id,
                  question: entry.question,
                  session_title: entry.session_title,
                  is_correct: entry.is_correct,
                  difficulty: entry.difficulty || "",
                });
              return next;
            })
          }
          title={entry.question}
          detail={
            <>
              {joinDetail(entry.material_title || entry.session_title, entry.section_title)}
              {entry.user_answer && !entry.is_correct ? <span className="tm-ref-tag is-wrong">{t("shell.ref.wrong")}</span> : null}
            </>
          }
        />
      ))}
    </ReferencePanel>
  );
}
