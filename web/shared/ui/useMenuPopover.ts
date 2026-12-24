"use client";
// Modified by the Gradus project, 2026.

import {
  useEffect,
  useRef,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";

/**
 * Menu-button behaviour for a small popover: focus the first item on open,
 * close on outside pointer or Escape (returning focus to the trigger), and
 * move between `[role="menuitem"]`s with the arrow keys.
 *
 * `layerRef` is for a menu rendered in a portal, outside the trigger's
 * subtree: outside-pointer dismissal and keyboard navigation treat both
 * elements as the popover.
 */
export function useMenuPopover<T extends HTMLElement>(
  open: boolean,
  setOpen: Dispatch<SetStateAction<boolean>>,
  layerRef?: RefObject<HTMLElement | null>,
) {
  const rootRef = useRef<T>(null);
  useEffect(() => {
    if (!open) return;
    const root = rootRef.current;
    const parts = () => [root, layerRef?.current];
    const items = () =>
      parts().flatMap((part) => [
        ...(part?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []),
      ]);
    (
      root?.querySelector<HTMLElement>(
        '[role="menuitem"][aria-current="page"]',
      ) ?? items()[0]
    )?.focus();
    const dismiss = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!parts().some((part) => part?.contains(target))) setOpen(false);
    };
    const keys = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        root?.querySelector<HTMLElement>('[aria-haspopup="menu"]')?.focus();
        return;
      }
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      event.preventDefault();
      const menuItems = items();
      const index = menuItems.indexOf(document.activeElement as HTMLElement);
      const next = event.key === "ArrowDown" ? index + 1 : index - 1;
      menuItems[(next + menuItems.length) % menuItems.length]?.focus();
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", keys);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", keys);
    };
  }, [open, setOpen, layerRef]);
  return rootRef;
}
