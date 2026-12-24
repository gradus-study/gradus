// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { Download, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useDevice } from "@/hooks/useDevice";
import Tooltip from "@/shared/ui/Tooltip";

import {
  downloadReplyMarkdown,
  replyTitle,
  type ReplyTurn,
} from "./message-export";
import { ReplyPdfStage } from "./ReplyPdfStage";

/**
 * Export a finished reply as Markdown or PDF. The export action sits after
 * copy and regenerate in the reply's action row and opens a popover under its
 * button (bottom sheets on a phone).
 */
export function ReplyActions({ turn }: { turn: ReplyTurn }) {
  return (
    <>
      <ExportReplyAction turn={turn} />
    </>
  );
}

const ITEMS = '[role="menuitem"]';
const POPOVER_WIDTH = 248;
const MARGIN = 8;

/**
 * Opens `children` under (or above) the trigger, kept on screen; on a phone,
 * a bottom sheet over a scrim. Focus moves in on open and back to the trigger
 * on Escape; a pointer outside, scrolling the page or tabbing out closes it.
 */
function ReplyPopover({
  id,
  label,
  open,
  onClose,
  triggerRef,
  role,
  children,
}: {
  id: string;
  label: string;
  open: boolean;
  onClose: () => void;
  triggerRef: RefObject<HTMLButtonElement | null>;
  role: "menu" | "dialog";
  children: ReactNode;
}) {
  const { isMobile } = useDevice();
  const panelRef = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);

  // Placed before the first paint of each opening; a sheet needs no place.
  useLayoutEffect(() => {
    if (!open || isMobile) return;
    const trigger = triggerRef.current;
    const panel = panelRef.current;
    if (!trigger || !panel) return;
    const rect = trigger.getBoundingClientRect();
    const height = panel.offsetHeight;
    const below = rect.bottom + 4;
    const top = below + height + MARGIN > window.innerHeight ? Math.max(MARGIN, rect.top - 4 - height) : below;
    const left = Math.max(MARGIN, Math.min(rect.left, window.innerWidth - POPOVER_WIDTH - MARGIN));
    setPosition({ top, left });
  }, [open, isMobile, triggerRef]);

  useEffect(() => {
    if (!open) return;
    const panel = panelRef.current;
    (panel?.querySelector<HTMLElement>(`${ITEMS}:not([aria-disabled="true"])`) ?? panel?.querySelector<HTMLElement>("input"))?.focus({
      preventScroll: true,
    });
  }, [open, position]);

  useEffect(() => {
    if (!open) return;
    const inside = (node: EventTarget | null) =>
      node instanceof Node && Boolean(panelRef.current?.contains(node) || triggerRef.current?.contains(node));
    const dismiss = (event: PointerEvent) => {
      if (!inside(event.target)) onClose();
    };
    // A popover hung from a message would drift off it as the thread scrolls.
    const scrolled = (event: Event) => {
      if (!isMobile && !inside(event.target)) onClose();
    };
    const resized = () => onClose();
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("scroll", scrolled, true);
    window.addEventListener("resize", resized);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("scroll", scrolled, true);
      window.removeEventListener("resize", resized);
    };
  }, [open, onClose, isMobile, triggerRef]);

  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onClose();
      triggerRef.current?.focus();
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    if ((event.target as HTMLElement).tagName === "INPUT") return;
    const items = [...(panelRef.current?.querySelectorAll<HTMLElement>(ITEMS) ?? [])];
    if (!items.length) return;
    const index = items.indexOf(document.activeElement as HTMLElement);
    const next =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? items.length - 1
          : event.key === "ArrowDown"
            ? (index + 1) % items.length
            : (index - 1 + items.length) % items.length;
    event.preventDefault();
    items[next]?.focus();
  };

  if (!open || typeof document === "undefined") return null;
  const panel = (
    <div
      ref={panelRef}
      id={id}
      role={role}
      aria-label={label}
      className={`dt-popover tm-reply-popover${isMobile ? " is-sheet" : ""}`}
      style={isMobile ? undefined : position ? { top: position.top, left: position.left } : { visibility: "hidden" }}
      onKeyDown={onKeyDown}
      onBlur={(event) => {
        // Focus leaving for nowhere (a click on empty space) is the pointer handler's call.
        const next = event.relatedTarget;
        if (next && !panelRef.current?.contains(next) && !triggerRef.current?.contains(next)) onClose();
      }}
    >
      {children}
    </div>
  );
  return createPortal(
    <>
      {isMobile ? <div className="tm-sheet-scrim" aria-hidden onClick={onClose} /> : null}
      {panel}
    </>,
    document.body,
  );
}

function ActionButton({
  label,
  icon,
  open,
  controls,
  popup,
  onClick,
  buttonRef,
}: {
  label: string;
  icon: ReactNode;
  open: boolean;
  controls: string;
  popup: "menu" | "dialog";
  onClick: () => void;
  buttonRef: RefObject<HTMLButtonElement | null>;
}) {
  return (
    <Tooltip label={label} side="top">
      <button
        ref={buttonRef}
        type="button"
        aria-label={label}
        aria-haspopup={popup}
        aria-expanded={open}
        aria-controls={open ? controls : undefined}
        onClick={onClick}
        className="inline-flex items-center justify-center rounded-md p-1 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)]/50 hover:text-[var(--foreground)]"
      >
        {icon}
      </button>
    </Tooltip>
  );
}

function ExportReplyAction({ turn }: { turn: ReplyTurn }) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  /** The reply's title and export time, frozen when the menu item is chosen. */
  const [printed, setPrinted] = useState<{ title: string; at: Date } | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const id = useId();
  const close = useCallback(() => setOpen(false), []);
  const settled = useCallback(() => setPrinted(null), []);
  const title = () => replyTitle(turn, t("shell.message.untitledReply"));

  const exportAs = (format: "markdown" | "pdf") => {
    close();
    triggerRef.current?.focus({ preventScroll: true });
    if (format === "markdown") {
      downloadReplyMarkdown(turn, title());
      return;
    }
    // One document at a time: a second click while the first is still being
    // laid out would open a second dialog on the same reply.
    if (printed) return;
    // The PDF is built from the reply's Markdown, not from the chat DOM.
    setPrinted({ title: title(), at: new Date() });
  };

  const label = t("shell.message.export");
  return (
    <>
      <ActionButton
        label={label}
        // The PDF takes a moment to lay out; the button says the work is happening.
        icon={
          printed ? (
            <Loader2 size={15} className="animate-spin" aria-hidden />
          ) : (
            <Download size={15} strokeWidth={1.5} />
          )
        }
        open={open}
        controls={id}
        popup="menu"
        buttonRef={triggerRef}
        onClick={() => setOpen((value) => !value)}
      />
      <ReplyPopover id={id} label={label} open={open} onClose={close} triggerRef={triggerRef} role="menu">
        <p className="dt-menu-label" aria-hidden>
          {label}
        </p>
        <button type="button" role="menuitem" className="dt-menu-item" onClick={() => exportAs("markdown")}>
          {t("shell.message.markdown")}
        </button>
        <button type="button" role="menuitem" className="dt-menu-item" onClick={() => exportAs("pdf")}>
          {t("shell.message.pdf")}
        </button>
      </ReplyPopover>
      {printed ? (
        <ReplyPdfStage
          turn={turn}
          title={printed.title}
          exportedAt={printed.at}
          language={i18n.language}
          questionLabel={t("shell.message.question")}
          onSettled={settled}
        />
      ) : null}
    </>
  );
}
