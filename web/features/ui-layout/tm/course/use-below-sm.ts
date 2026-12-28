// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useSyncExternalStore } from "react";

const SMALL_SCREEN_QUERY = "(max-width: 639.98px)";

/**
 * Whether the viewport is below Tailwind's sm breakpoint. A server render
 * cannot know the width, so it answers false and lays out for wider screens.
 */
export function useBelowSm(): boolean {
  return useSyncExternalStore(
    (onStoreChange) => {
      if (typeof window === "undefined" || !window.matchMedia) return () => {};
      const query = window.matchMedia(SMALL_SCREEN_QUERY);
      query.addEventListener("change", onStoreChange);
      return () => query.removeEventListener("change", onStoreChange);
    },
    () => typeof window !== "undefined" && window.matchMedia(SMALL_SCREEN_QUERY).matches,
    () => false,
  );
}
