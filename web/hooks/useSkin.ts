// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useSyncExternalStore } from "react";
import {
  getStoredThemePreference,
  setSkinPreference,
  THEME_STORAGE_EVENT,
  THEME_STORAGE_KEY,
  type ThemePreference,
} from "@/lib/theme";
import {
  CLARITY_APPEARANCE_STORAGE_KEY,
  RADIX_APPEARANCE_STORAGE_KEY,
  DEFAULT_CLARITY_APPEARANCE,
  DEFAULT_SKIN,
  SKIN_EVENT,
  SKIN_STORAGE_KEY,
  readClarityAppearance,
  readStoredSkin,
  type ClarityAppearance,
  type Skin,
} from "@/lib/theme-skins";

function subscribe(onChange: () => void): () => void {
  const onStorage = (event: StorageEvent) => {
    if (
      event.key !== SKIN_STORAGE_KEY &&
      event.key !== CLARITY_APPEARANCE_STORAGE_KEY &&
      event.key !== RADIX_APPEARANCE_STORAGE_KEY &&
      event.key !== THEME_STORAGE_KEY
    )
      return;
    // Another tab switched; repaint this tab's skin and light/dark classes.
    setSkinPreference(readStoredSkin(), { store: false });
    onChange();
  };
  window.addEventListener(SKIN_EVENT, onChange);
  window.addEventListener(THEME_STORAGE_EVENT, onChange);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(SKIN_EVENT, onChange);
    window.removeEventListener(THEME_STORAGE_EVENT, onChange);
    window.removeEventListener("storage", onStorage);
  };
}

/** The active skin. SSR and hydration render the default, then adopt. */
export function useSkin(): Skin {
  return useSyncExternalStore(subscribe, readStoredSkin, () => DEFAULT_SKIN);
}

/** Each light/dark skin keeps its own browser-local choice. */
export function useClarityAppearance(skin: "clarity" | "radix" = "clarity"): ClarityAppearance {
  return useSyncExternalStore(
    subscribe,
    () => readClarityAppearance(skin),
    () => DEFAULT_CLARITY_APPEARANCE,
  );
}

/** The browser-local upstream palette (Cream / Snow / Dark / Glass / system). */
export function useStoredThemePreference(): ThemePreference | null {
  return useSyncExternalStore(subscribe, getStoredThemePreference, () => null);
}
