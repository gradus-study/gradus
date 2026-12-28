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
import { useResourceReuse } from "@/components/chat/home/ResourceReuse";
import { useDevice } from "@/hooks/useDevice";
import type { ResourceKind } from "@/lib/resource-reuse";
import { listSessions, searchSessions, type SessionSummary } from "@/lib/session-api";
import { displaySessionTitle } from "@/lib/session-title";

/** The ＋ menu's history reference panel, positioned beside the composer. */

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
