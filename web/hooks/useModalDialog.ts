"use client";
// Modified by the Gradus project, 2026.

import { useEffect, useRef, type RefObject } from "react";

const FOCUSABLE = [
  "button:not([disabled])",
  "[href]",
  "input:not([disabled])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  "[tabindex]:not([tabindex='-1'])",
  '[contenteditable="true"]',
].join(",");

/**
 * Marks everything outside the branch that holds `container` as `inert`, so a
 * modal's background cannot be tabbed into or read while it is open (WCAG
 * 2.4.3, ARIA APG dialog pattern). Elements already inert are left alone; the
 * ones this call set are cleared when `active` turns false.
 */
export function useInertBackground(
  container: RefObject<HTMLElement | null>,
  active: boolean,
) {
  useEffect(() => {
    const node = container.current;
    if (!active || !node || typeof document === "undefined") return;
    const marked: HTMLElement[] = [];
    for (
      let current: HTMLElement | null = node;
      current && current !== document.body;
      current = current.parentElement
    ) {
      for (const sibling of Array.from(current.parentElement?.children ?? [])) {
        if (!(sibling instanceof HTMLElement) || sibling === current) continue;
        if (sibling.hasAttribute("inert")) continue;
        sibling.setAttribute("inert", "");
        marked.push(sibling);
      }
    }
    return () => {
      for (const element of marked) element.removeAttribute("inert");
    };
  }, [active, container]);
}

/**
 * Escape, focus trap, initial focus, focus restoration and an inert
 * background for app dialogs.
 *
 * The first focusable control receives focus unless one is marked
 * `data-modal-initial-focus` (the field the dialog exists for). `Tab` and
 * `Shift+Tab` cycle inside; Escape calls `onClose` unless `closeDisabled`.
 * `active` is false while a dialog that stays mounted is closed; a dialog
 * rendered only while it is open leaves it at the default.
 */
export function useModalDialog(
  onClose: () => void,
  closeDisabled = false,
  returnFocusRef?: RefObject<HTMLElement | null>,
  active = true,
): RefObject<HTMLDivElement | null> {
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  const disabledRef = useRef(closeDisabled);
  useInertBackground(dialogRef, active);

  useEffect(() => {
    closeRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    disabledRef.current = closeDisabled;
  }, [closeDisabled]);

  useEffect(() => {
    if (!active) return;
    const dialog = dialogRef.current;
    if (!dialog) return;
    const previousFocus =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    const returnFocus = returnFocusRef?.current ?? previousFocus;
    // Focus now, in the effect: the dialog's controls are committed, and a
    // later tick would move focus after React (and a test) has moved on.
    const first =
      dialog.querySelector<HTMLElement>("[data-modal-initial-focus]") ??
      dialog.querySelector<HTMLElement>("[data-autofocus]") ??
      dialog.querySelector<HTMLElement>(FOCUSABLE);
    (first ?? dialog).focus();

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (!disabledRef.current) {
          event.preventDefault();
          // The dialog owns Escape: other listeners (a drawer, a panel) stay put.
          event.stopPropagation();
          closeRef.current();
        }
        return;
      }
      if (event.key !== "Tab") return;
      const focusable = Array.from(
        dialog.querySelectorAll<HTMLElement>(FOCUSABLE),
      ).filter((element) => !element.closest("[inert]"));
      if (focusable.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable.at(-1) ?? first;
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      if (returnFocus?.isConnected) returnFocus.focus();
    };
  }, [active, returnFocusRef]);

  return dialogRef;
}
