// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useRef, type Dispatch, type SetStateAction } from "react";

const ITEMS = '[role="menuitem"], [role="menuitemradio"], [role="menuitemcheckbox"]';

export interface TmMenuOptions {
  /** Bumped when the menu swaps its items in place (a submenu). */
  view?: unknown;
  /**
   * False while the menu is not yet placed (a menu positioned after it
   * mounts): focus moves in once it is.
   */
  ready?: boolean;
  /**
   * Escape or ← inside a submenu: go back one level instead of closing.
   * Returns true when it handled the key.
   */
  onBack?: (key: "Escape" | "ArrowLeft") => boolean;
}

/**
 * Menu-button behaviour (ARIA APG) for the composer and course menus: once the
 * menu is open and placed, focus the checked item, else the first; arrows,
 * Home and End move; Escape closes and returns focus to the trigger (or goes
 * back from a submenu); Tab or a pointer outside closes. Items marked
 * `aria-disabled` stay reachable, as the pattern asks.
 *
 * `rootRef` holds the trigger (and the menu, when it renders in place);
 * `menuRef` is the menu itself, which may be portalled elsewhere (a phone's
 * bottom sheet).
 */
export function useTmMenu<T extends HTMLElement>(
  open: boolean,
  setOpen: Dispatch<SetStateAction<boolean>>,
  options: TmMenuOptions = {},
) {
  const { view = null, ready = true } = options;
  const rootRef = useRef<T>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const onBackRef = useRef(options.onBack);
  useEffect(() => {
    onBackRef.current = options.onBack;
  });

  useEffect(() => {
    if (!open || !ready) return;
    const menu = menuRef.current ?? rootRef.current;
    const first =
      menu?.querySelector<HTMLElement>('[aria-checked="true"][role^="menuitem"]') ??
      menu?.querySelector<HTMLElement>(ITEMS);
    first?.focus();
  }, [open, view, ready]);

  useEffect(() => {
    if (!open) return;
    const inside = (node: Node | null) =>
      Boolean(node && (rootRef.current?.contains(node) || menuRef.current?.contains(node)));
    // Menus open from a menu button; the persona chip's explanation opens
    // from a dialog button. Either way, Escape must land back on it.
    const trigger = () =>
      rootRef.current?.querySelector<HTMLElement>(
        '[aria-haspopup="menu"], [aria-haspopup="dialog"], button',
      );
    const dismiss = (event: PointerEvent) => {
      if (!inside(event.target as Node)) setOpen(false);
    };
    const keys = (event: KeyboardEvent) => {
      if (!inside(document.activeElement)) return;
      if (event.key === "Escape" || event.key === "ArrowLeft") {
        const inMenu = menuRef.current?.contains(document.activeElement) ?? false;
        if (inMenu && onBackRef.current?.(event.key)) {
          event.preventDefault();
          event.stopPropagation();
          return;
        }
        if (event.key === "ArrowLeft") return;
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        trigger()?.focus();
        return;
      }
      if (event.key === "Tab") {
        setOpen(false);
        return;
      }
      const menu = menuRef.current ?? rootRef.current;
      const list = [...(menu?.querySelectorAll<HTMLElement>(ITEMS) ?? [])];
      if (!list.length) return;
      const index = list.indexOf(document.activeElement as HTMLElement);
      let next = -1;
      if (event.key === "ArrowDown") next = (index + 1) % list.length;
      else if (event.key === "ArrowUp") next = (index - 1 + list.length) % list.length;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = list.length - 1;
      else return;
      event.preventDefault();
      list[next]?.focus();
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", keys, true);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", keys, true);
    };
  }, [open, setOpen]);

  return { rootRef, menuRef };
}
