// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useRef, type RefObject } from "react";

/**
 * What the learner did since the conversation was opened or last sent to:
 * nothing, only wrote the message, or anything else (a choice, a setting, an
 * answer picked in a card). A refused message is stored, the rest is not.
 */
export type LearnerTouch = "none" | "message" | "other";

export interface TouchedConversation {
  key: string;
  /** The key this conversation had before the server saved it. */
  boundFromKey?: string | null;
  /** The server has it, so opening it shows the server's settings. */
  saved: boolean;
  isStreaming: boolean;
  /** The last turn failed, so the server may not have the message. */
  sendFailed: boolean;
}

const EVENTS = ["click", "keydown", "input", "change", "paste", "cut", "drop"] as const;
const SCROLL_KEYS = new Set([
  "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PageUp", "PageDown", "Home", "End", " ",
]);
const MODIFIER_KEYS = new Set(["Shift", "Control", "Alt", "AltGraph", "Meta", "CapsLock"]);
const TEXT = "textarea, [contenteditable='true']";
/** Where scroll keys, Tab and browser shortcuts act on a control instead. */
const CONTROLS = `${TEXT}, input, select, button, summary, audio, video, [role='slider'],
  [role='listbox'], [role='option'], [role='menu'], [role='radiogroup'], [role='tree'], [role='grid']`;

function touchOf(event: Event): LearnerTouch {
  const target = event.target instanceof Element ? event.target : null;
  const composer = target?.closest("[data-main-composer]");
  const writing = Boolean(composer && target?.closest(TEXT));
  if (event instanceof KeyboardEvent) {
    if (MODIFIER_KEYS.has(event.key)) return "none";
    const moves = event.key === "Tab" || SCROLL_KEYS.has(event.key);
    const shortcut = event.ctrlKey || event.metaKey || event.altKey;
    // Tab and shortcuts change nothing by themselves outside text.
    if ((moves || shortcut) && !target?.closest(moves && event.key !== "Tab" ? CONTROLS : TEXT)) {
      return "none";
    }
    // Enter picks the highlighted entry of the composer's suggestion list.
    if (writing && composer?.querySelector("[role='listbox']")) return "other";
  }
  if (writing && event.type !== "drop") return "message";
  if (event.type === "click" && target?.closest("[data-send-message]")) return "message";
  return "other";
}

/**
 * Records any input, choice or change on the page. Listing what a reload loses
 * always misses something, so everything counts except scrolling and moving
 * between conversations in the sidebar.
 */
export function useLearnerTouch(conversation: TouchedConversation): {
  touch: RefObject<LearnerTouch>;
  /** The composer sent its message, and with it the settings chosen for it. */
  messageSent: () => void;
} {
  const { key, boundFromKey, saved, isStreaming, sendFailed } = conversation;
  const touch = useRef<LearnerTouch>("none");
  /** What a message on its way was sent with; null when none is. */
  const beforeSend = useRef<LearnerTouch | null>(null);
  const navigating = useRef(false);
  const seen = useRef({ key, isStreaming });

  useEffect(() => {
    const add = (next: LearnerTouch) => {
      if (next === "none") return;
      navigating.current = false;
      if (touch.current !== "other") touch.current = next;
    };
    const onEvent = (event: Event) => {
      const inSidebar = event.target instanceof Element && event.target.closest("[data-app-sidebar]");
      // Typing there (a new title) counts; opening a conversation does not.
      if (inSidebar && (event.type === "click" || event.type === "keydown")) {
        if (event.type === "click") navigating.current = true;
        return;
      }
      add(touchOf(event));
    };
    // Events inside a frame stay there; only the focus moving into it shows.
    const onBlur = () => {
      if (document.activeElement instanceof HTMLIFrameElement) add("other");
    };
    for (const name of EVENTS) window.addEventListener(name, onEvent, true);
    window.addEventListener("blur", onBlur);
    return () => {
      for (const name of EVENTS) window.removeEventListener(name, onEvent, true);
      window.removeEventListener("blur", onBlur);
    };
  }, []);

  useEffect(() => {
    const previous = seen.current;
    seen.current = { key, isStreaming };
    if (key !== previous.key && boundFromKey !== previous.key) {
      // A new draft can also come from a choice on this page, which it carries
      // and the server does not know: only the sidebar opens an untouched one.
      if (saved || navigating.current) touch.current = "none";
      navigating.current = false;
      beforeSend.current = null;
    } else if (!isStreaming && beforeSend.current && (previous.isStreaming || sendFailed)) {
      const before = beforeSend.current;
      beforeSend.current = null;
      if (sendFailed && touch.current !== "other" && before !== "none") touch.current = before;
    }
  }, [boundFromKey, isStreaming, key, saved, sendFailed]);

  // Called by the composer, not read from `isStreaming`: a regenerated answer
  // or a queued message also starts a turn, without what was chosen since.
  const messageSent = useCallback(() => {
    beforeSend.current = touch.current;
    touch.current = "none";
  }, []);

  return { touch, messageSent };
}
