// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useLayoutEffect, useRef } from "react";

/**
 * Keyboard shortcuts for a practice card: 1–4 choose an option, Enter checks
 * the answer or moves to the next card once it has been checked.
 *
 * The listener lives on the window so the shortcuts work wherever focus sits
 * on the card, but it yields to text entry (the typed-answer box) and to
 * focused buttons/links, whose own Enter handling must win. It also stays
 * quiet while a modal dialog is open, since that dialog owns the keyboard.
 */
export interface PracticeShortcutOptions {
  /** How many of the card's options the number keys address (at most four). */
  optionCount: number;
  onChoose?: (index: number) => void;
  /** Enter before the answer is checked. */
  onCheck?: () => void;
  /** Enter after the answer is checked. */
  onNext?: () => void;
}

function isTextEntry(target: EventTarget | null): boolean {
  if (target instanceof HTMLTextAreaElement) return true;
  if (target instanceof HTMLElement && target.isContentEditable) return true;
  if (!(target instanceof HTMLInputElement)) return false;
  const type = (target.getAttribute("type") ?? "text").toLowerCase();
  return ![
    "button",
    "checkbox",
    "color",
    "file",
    "hidden",
    "image",
    "radio",
    "range",
    "reset",
    "submit",
  ].includes(type);
}

export function usePracticeShortcuts({
  optionCount,
  onChoose,
  onCheck,
  onNext,
}: PracticeShortcutOptions) {
  // Bound once: the handlers change with every answer, the listener does not.
  // Kept current in a layout effect so the update lands with the commit: a
  // keystroke that arrives right after the card finishes loading otherwise
  // reads the previous render's values and is dropped (the listener still saw
  // zero options).
  const latest = useRef({ optionCount, onChoose, onCheck, onNext });
  useLayoutEffect(() => {
    latest.current = { optionCount, onChoose, onCheck, onNext };
  });

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (isTextEntry(event.target)) return;
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;

      const { optionCount: count, onChoose: choose, onCheck: check, onNext: next } =
        latest.current;
      const key = event.key;
      if (key.length === 1 && key >= "1" && key <= "4") {
        const index = Number(key) - 1;
        if (index < count && choose) {
          event.preventDefault();
          choose(index);
        }
        return;
      }
      if (key !== "Enter") return;
      // A focused button or link already turns Enter into its own action.
      if (event.target instanceof Element && event.target.closest("button, a[href]")) return;
      if (next) {
        event.preventDefault();
        next();
      } else if (check) {
        event.preventDefault();
        check();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
}
