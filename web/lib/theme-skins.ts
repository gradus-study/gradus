// MIT-licensed project file (not derived from DeepTutor sources).
import { browserStorage } from "@/shared/storage";

/**
 * The skin axis of the theme: the look (colours and scale tokens) as opposed
 * to the light/dark choice, which `lib/theme.ts` picks through the class on
 * <html> (light / dark / snow / glass). The two axes are independent.
 *
 * - `clarity`: the default. Neutral surfaces, one blue accent, a light and a
 *   dark variant. Its light/dark choice is its own browser-local key
 *   (`CLARITY_APPEARANCE_STORAGE_KEY`: system, light or dark), never the
 *   upstream palette key, so trying Clarity never changes the palette the
 *   upstream skin comes back to.
 * - `deeptutor`: the upstream palettes (Pure white, Cream, Dark, Glass) as they
 *   are, chosen in this browser and stored in `deeptutor-theme`.
 * - `radix`: Radix Slate + Blue, with light/dark variants and its own
 *   browser-local appearance key; switching skins preserves each choice.
 *
 * A new skin is one entry in `SKINS` plus a `[data-skin="<name>"]` block in
 * `app/themes/tokens.css`. The choice is a browser-local preference, never
 * account data. `ThemeScript` mirrors it onto `<html data-skin>` before
 * hydration; a stored choice wins, a missing or unknown one gets the default.
 */
export type Skin = "clarity" | "deeptutor" | "radix";

export const SKINS: readonly Skin[] = ["clarity", "deeptutor", "radix"];
export const DEFAULT_SKIN: Skin = "clarity";
export const SKIN_STORAGE_KEY = "deeptutor-skin";
export const SKIN_ATTRIBUTE = "data-skin";
/** Same-tab change notification; other tabs hear the storage event. */
export const SKIN_EVENT = "deeptutor:skin";

/** Clarity's light/dark choice; "system" (the default) follows the OS. */
export type ClarityAppearance = "system" | "light" | "dark";
export const CLARITY_APPEARANCES: readonly ClarityAppearance[] = ["system", "light", "dark"];
export const CLARITY_APPEARANCE_STORAGE_KEY = "deeptutor-clarity-appearance";
export const DEFAULT_CLARITY_APPEARANCE: ClarityAppearance = "system";
export const RADIX_APPEARANCE_STORAGE_KEY = "deeptutor-radix-appearance";

export function isClarityAppearance(value: unknown): value is ClarityAppearance {
  return typeof value === "string" && (CLARITY_APPEARANCES as readonly string[]).includes(value);
}

/** Each light/dark skin's missing or unknown preference follows the OS. */
export function readClarityAppearance(skin: "clarity" | "radix" = "clarity"): ClarityAppearance {
  if (typeof window === "undefined") return DEFAULT_CLARITY_APPEARANCE;
  try {
    const key = skin === "radix" ? RADIX_APPEARANCE_STORAGE_KEY : CLARITY_APPEARANCE_STORAGE_KEY;
    const stored = browserStorage.readRaw("local", key);
    return isClarityAppearance(stored) ? stored : DEFAULT_CLARITY_APPEARANCE;
  } catch {
    return DEFAULT_CLARITY_APPEARANCE;
  }
}

export function writeClarityAppearance(
  mode: ClarityAppearance,
  skin: "clarity" | "radix" = "clarity",
): void {
  if (typeof window === "undefined") return;
  try {
    const key = skin === "radix" ? RADIX_APPEARANCE_STORAGE_KEY : CLARITY_APPEARANCE_STORAGE_KEY;
    browserStorage.writeRaw("local", key, mode);
  } catch {
    /* storage may be disabled; the classes still apply for this load */
  }
  window.dispatchEvent(new CustomEvent(SKIN_EVENT, { detail: { [skin]: mode } }));
}

export function isSkin(value: unknown): value is Skin {
  return typeof value === "string" && (SKINS as readonly string[]).includes(value);
}

/** Stored skin; a missing or unknown value falls back to the default. */
export function readStoredSkin(): Skin {
  if (typeof window === "undefined") return DEFAULT_SKIN;
  try {
    const stored = browserStorage.readRaw("local", SKIN_STORAGE_KEY);
    return isSkin(stored) ? stored : DEFAULT_SKIN;
  } catch {
    return DEFAULT_SKIN;
  }
}

export function applySkinToDocument(skin: Skin): void {
  if (typeof document === "undefined") return;
  document.documentElement.setAttribute(SKIN_ATTRIBUTE, skin);
}

/** Apply the stored skin to the document; returns the skin now in effect. */
export function initializeSkin(): Skin {
  const skin = readStoredSkin();
  applySkinToDocument(skin);
  return skin;
}

/**
 * Store and paint a skin. Callers that also need the light/dark class redone
 * (the skin decides how a palette maps onto it) use `setSkinPreference` in
 * lib/theme.ts instead.
 */
export function setSkin(skin: Skin): void {
  if (typeof window === "undefined") return;
  try {
    browserStorage.writeRaw("local", SKIN_STORAGE_KEY, skin);
  } catch {
    /* storage may be disabled; the attribute still applies for this load */
  }
  applySkinToDocument(skin);
  window.dispatchEvent(new CustomEvent(SKIN_EVENT, { detail: { skin } }));
}
