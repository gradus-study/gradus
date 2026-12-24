"use client";
// MIT-licensed project file (not derived from DeepTutor sources).
// Cmd/Ctrl+F belongs to the conversation while the chat view is mounted.

import { useCallback, useEffect, useRef, useState } from "react";

import { SHORTCUTS, matchesShortcut } from "@/lib/shortcuts";

/**
 * A modal surface owns the keyboard while it is open: opening find behind it
 * would move focus out of a focus trap, and Escape belongs to the dialog.
 *
 * Most dialogs unmount when closed, but some panes stay in the DOM and mark
 * themselves hidden instead (`SessionViewerPanel` is always mounted with
 * `aria-hidden` and `inert` while closed). Existence alone therefore cannot
 * mean "a dialog is open"; ask whether the marked element can actually take
 * part in the page.
 */
function isVisibleDialog(dialog: HTMLElement): boolean {
  if (dialog.hidden || dialog.closest("[hidden], [inert], [aria-hidden='true']")) {
    return false;
  }
  const withVisibility = dialog as HTMLElement & {
    checkVisibility?: () => boolean;
  };
  if (
    typeof withVisibility.checkVisibility === "function" &&
    !withVisibility.checkVisibility()
  ) {
    return false;
  }
  for (
    let node: HTMLElement | null = dialog;
    node;
    node = node.parentElement
  ) {
    const style = window.getComputedStyle(node);
    if (style.display === "none" || style.visibility === "hidden") {
      return false;
    }
  }
  return true;
}

function dialogOwnsKeyboard(): boolean {
  return Array.from(
    document.querySelectorAll<HTMLElement>(
      '[role="dialog"], [role="alertdialog"]',
    ),
  ).some(isVisibleDialog);
}

/**
 * The conversation owns Cmd/Ctrl+F for as long as it is on screen: the
 * browser's page find is not useful beside a single long transcript, and
 * requiring a click inside the chat first made the shortcut unpredictable.
 *
 * Escape closes the bar and puts focus back where it was — the header button
 * or the composer the shortcut was pressed from. The chat root is the
 * fallback for the rare case where a shortcut fires while nothing is focused.
 */
export function useChatFindShortcut(enabled: boolean) {
  const rootRef = useRef<HTMLDivElement>(null);
  const [findOpen, setFindOpen] = useState(false);
  // Bumped on every open request. While the bar is already open this is the
  // only signal that focus belongs in its input again: `setFindOpen(true)` is
  // a no-op once it is true.
  const [focusRequest, setFocusRequest] = useState(0);
  const openRef = useRef(false);
  const restoreFocusRef = useRef<HTMLElement | null>(null);

  const openFind = useCallback(() => {
    if (!enabled) return;
    if (!openRef.current) {
      const active = document.activeElement;
      restoreFocusRef.current =
        active instanceof HTMLElement &&
        active !== document.body &&
        active.isConnected
          ? active
          : rootRef.current;
    }
    openRef.current = true;
    setFindOpen(true);
    setFocusRequest((request) => request + 1);
  }, [enabled]);

  const closeFind = useCallback(() => {
    setFindOpen(false);
  }, []);

  useEffect(() => {
    if (findOpen) {
      openRef.current = true;
      return;
    }
    if (!openRef.current) return;
    openRef.current = false;
    const target = restoreFocusRef.current;
    restoreFocusRef.current = null;
    // Leaving the conversation (enabled false) is not a close: the next one
    // must start with no focus memory from this one.
    if (enabled && target?.isConnected) target.focus();
  }, [enabled, findOpen]);

  useEffect(() => {
    if (!enabled) {
      // The conversation surface is gone (new/empty session); the transient
      // find state must not survive into the next one.
      openRef.current = false;
      restoreFocusRef.current = null;
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setFindOpen(false);
    }
  }, [enabled]);

  useEffect(() => {
    if (!enabled) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      if (dialogOwnsKeyboard()) return;
      if (event.key === "Escape" && openRef.current) {
        event.preventDefault();
        closeFind();
        return;
      }
      if (!matchesShortcut(event, SHORTCUTS.find)) return;
      event.preventDefault();
      openFind();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [closeFind, enabled, openFind]);

  return { rootRef, findOpen, openFind, closeFind, focusRequest };
}
