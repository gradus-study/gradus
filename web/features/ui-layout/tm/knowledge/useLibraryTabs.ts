// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useRef, type KeyboardEvent } from "react";

import type { LibraryTab } from "./catalog-model";

/**
 * Roving tabindex for the library tablist (ARIA APG): one stop in the Tab
 * order, arrows move in a loop, Home and End jump to the ends. Selecting a
 * tab keeps focus on it.
 */
export function useLibraryTabs(
  tabs: readonly LibraryTab[],
  activeId: string | null,
  onSelect: (id: string | null) => void,
) {
  const refs = useRef(new Map<string, HTMLButtonElement>());
  const activeIndex = Math.max(
    0,
    tabs.findIndex((tab) => tab.id === activeId),
  );

  const setTabRef = useCallback(
    (tab: LibraryTab) => (node: HTMLButtonElement | null) => {
      if (node) refs.current.set(tab.slug, node);
      else refs.current.delete(tab.slug);
    },
    [],
  );

  const tabIndex = (tab: LibraryTab) =>
    tab === tabs[activeIndex] ? 0 : -1;

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!tabs.length) return;
    let next = activeIndex;
    switch (event.key) {
      case "ArrowRight":
        next = (activeIndex + 1) % tabs.length;
        break;
      case "ArrowLeft":
        next = (activeIndex - 1 + tabs.length) % tabs.length;
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = tabs.length - 1;
        break;
      default:
        return;
    }
    event.preventDefault();
    const tab = tabs[next];
    onSelect(tab.id);
    refs.current.get(tab.slug)?.focus();
  };

  return { setTabRef, tabIndex, onKeyDown };
}
