// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import Link from "next/link";
import {
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type FocusEvent,
  type KeyboardEvent,
  type MouseEvent,
} from "react";
import { Archive, Loader2, MoreHorizontal, Pencil, Pin, PinOff, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { sessionRoute } from "@/lib/mastery-session";
import type { SessionOrganizationPatch, SessionSummary } from "@/lib/session-api";
import { useMenuPopover } from "@/shared/ui/useMenuPopover";

export interface ConversationActions {
  onSelect: (sessionId: string) => void | Promise<void>;
  onRename: (sessionId: string, title: string) => void | Promise<void>;
  onDelete: (sessionId: string) => void | Promise<void>;
  onOrganize: (sessionId: string, patch: SessionOrganizationPatch) => void | Promise<void>;
}

/** Tree attributes for a conversation filed under a course. */
export interface ConversationTreeItem {
  level: number;
  tabIndex: 0 | -1;
  /** `session:<id>`, the tree's handle on this row. */
  dataKey: string;
  onFocus: (event: FocusEvent<HTMLLIElement>) => void;
  onKeyDown: (event: KeyboardEvent<HTMLLIElement>) => void;
}

const MENU_WIDTH = 188;
const MENU_HEIGHT = 200;

/**
 * One conversation in the sidebar: its title opens it, "⋯" holds rename,
 * pin, archive and delete. Archive is undone from Settings › Archive, so it
 * asks nothing; delete cannot be undone and is confirmed by the caller.
 */
export function ConversationRow({
  session,
  active,
  live,
  actions,
  treeItem,
}: {
  session: SessionSummary;
  active: boolean;
  live: boolean;
  actions: ConversationActions;
  treeItem?: ConversationTreeItem;
}) {
  const { t } = useTranslation();
  const title = session.title?.trim() || t("shell.untitled");
  const pinned = Boolean(session.preferences?.pinned);
  const [open, setOpen] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [draft, setDraft] = useState(title);
  const [position, setPosition] = useState<CSSProperties>({});
  const rootRef = useMenuPopover<HTMLLIElement>(open, setOpen);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  // The menu floats over the sidebar's scroller, so it follows the trigger
  // only while nothing moves: any scroll closes it.
  useEffect(() => {
    if (!open) return;
    const close = () => setOpen(false);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  useEffect(() => {
    if (renaming) inputRef.current?.select();
  }, [renaming]);

  const toggleMenu = () => {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (rect) {
      const below = rect.bottom + 4 + MENU_HEIGHT < window.innerHeight;
      setPosition({
        left: Math.max(8, Math.min(rect.right - MENU_WIDTH, window.innerWidth - MENU_WIDTH - 8)),
        ...(below
          ? { top: rect.bottom + 4, bottom: "auto" }
          : { top: "auto", bottom: window.innerHeight - rect.top + 4 }),
      });
    }
    setOpen((value) => !value);
  };

  const act = (run: () => void | Promise<void>) => () => {
    setOpen(false);
    void run();
  };

  // Enter or Escape ends the edit and then unmounts the field, which blurs it:
  // the first ending wins, so a cancelled edit is not saved by that blur.
  const finishing = useRef(false);
  const finishRename = (save: boolean) => {
    if (finishing.current) return;
    finishing.current = true;
    setRenaming(false);
    const next = draft.trim();
    if (save && next && next !== title) void actions.onRename(session.session_id, next);
    // The options button comes back with the title; focus it once it is there.
    requestAnimationFrame(() => triggerRef.current?.focus());
  };

  const openConversation = (event: MouseEvent<HTMLAnchorElement>) => {
    // Modifier clicks keep the browser's own "open in new tab".
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button === 1) return;
    event.preventDefault();
    void actions.onSelect(session.session_id);
  };

  return (
    <li
      ref={rootRef}
      className="tm-row"
      role={treeItem ? "treeitem" : undefined}
      aria-label={treeItem ? title : undefined}
      aria-level={treeItem?.level}
      aria-selected={treeItem ? active : undefined}
      tabIndex={treeItem?.tabIndex}
      data-tree-key={treeItem?.dataKey}
      data-active={active || undefined}
      data-menu-open={open || undefined}
      onFocus={treeItem?.onFocus}
      onKeyDown={treeItem?.onKeyDown}
    >
      {renaming ? (
        <input
          ref={inputRef}
          className="tm-row-input"
          aria-label={t("shell.renameConversation")}
          value={draft}
          maxLength={200}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={() => finishRename(true)}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return;
            if (event.key === "Enter") finishRename(true);
            if (event.key === "Escape") {
              event.stopPropagation();
              finishRename(false);
            }
          }}
        />
      ) : (
        <Link
          href={sessionRoute(session)}
          prefetch={false}
          className="tm-row-main"
          aria-current={active ? "page" : undefined}
          // The row is the tab stop; Enter on it opens the conversation.
          tabIndex={treeItem ? -1 : undefined}
          onClick={openConversation}
        >
          <span className="tm-row-title">{title}</span>
          {live && (
            <span className="tm-row-live" role="status">
              <Loader2 size={13} strokeWidth={2} className="animate-spin motion-reduce:animate-none" aria-hidden />
              <span className="sr-only">{t("shell.replying")}</span>
            </span>
          )}
        </Link>
      )}
      {!renaming && (
        <button
          ref={triggerRef}
          type="button"
          className="tm-row-more"
          aria-label={t("shell.conversationOptions", { title })}
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={(event) => {
            event.stopPropagation();
            toggleMenu();
          }}
        >
          <MoreHorizontal size={16} strokeWidth={1.8} aria-hidden />
        </button>
      )}
      {open && (
        <div role="menu" aria-label={title} className="dt-popover tm-row-menu" style={position}>
          <button
            type="button"
            role="menuitem"
            className="dt-menu-item"
            onClick={() => {
              setOpen(false);
              setDraft(title);
              finishing.current = false;
              setRenaming(true);
            }}
          >
            <Pencil size={15} strokeWidth={1.6} aria-hidden />
            <span>{t("shell.rename")}</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="dt-menu-item"
            onClick={act(() => actions.onOrganize(session.session_id, { pinned: !pinned }))}
          >
            {pinned ? <PinOff size={15} strokeWidth={1.6} aria-hidden /> : <Pin size={15} strokeWidth={1.6} aria-hidden />}
            <span>{pinned ? t("shell.unpin") : t("shell.pin")}</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="dt-menu-item"
            onClick={act(() => actions.onOrganize(session.session_id, { archived: true }))}
          >
            <Archive size={15} strokeWidth={1.6} aria-hidden />
            <span>{t("shell.archive")}</span>
          </button>
          <div className="dt-menu-divider" />
          <button
            type="button"
            role="menuitem"
            className="dt-menu-item"
            onClick={act(() => actions.onDelete(session.session_id))}
          >
            <Trash2 size={15} strokeWidth={1.6} aria-hidden />
            <span>{t("shell.delete")}</span>
          </button>
        </div>
      )}
    </li>
  );
}
