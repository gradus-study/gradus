// Modified by the Gradus project, 2026.
/**
 * Theme persistence utilities.
 * An explicit palette is stored as itself. "system", and a missing value,
 * follow the OS and must not freeze the first detected palette into storage.
 */

import { browserStorage } from "@/shared/storage";
import {
  applySkinToDocument,
  initializeSkin,
  readClarityAppearance,
  readStoredSkin,
  setSkin,
  writeClarityAppearance,
  type ClarityAppearance,
  type Skin,
} from "@/lib/theme-skins";

export type Theme = "light" | "dark" | "glass" | "snow";

/** Explicit palette, or "system" to follow prefers-color-scheme. */
export type ThemePreference = Theme | "system";

export const THEME_STORAGE_KEY = "deeptutor-theme";

export const SIGNED_OUT_PATH_PREFIX = "/login";

/** Same-tab notification after a browser-local palette write. */
export const THEME_STORAGE_EVENT = "deeptutor:theme";

const EXPLICIT_THEMES = new Set<string>(["light", "dark", "glass", "snow"]);

type ThemeChangeListener = (theme: Theme) => void;
const themeListeners = new Set<ThemeChangeListener>();

let systemMedia: MediaQueryList | null = null;
let systemMediaHandler: ((event: MediaQueryListEvent) => void) | null = null;

function isExplicitTheme(value: string | null): value is Theme {
  return value !== null && EXPLICIT_THEMES.has(value);
}

/** Auth pages are always Clarity and follow the OS until an account exists. */
export function isSignedOutPage(): boolean {
  if (typeof window === "undefined") return false;
  const path = window.location.pathname;
  return path === SIGNED_OUT_PATH_PREFIX || path.startsWith(`${SIGNED_OUT_PATH_PREFIX}/`);
}

/** Whether a value is a preference this module can store. */
export function isThemePreference(value: unknown): value is ThemePreference {
  return typeof value === "string" && (value === "system" || isExplicitTheme(value));
}

function followsSystem(preference: ThemePreference | null): boolean {
  return preference === null || preference === "system";
}

/**
 * Subscribe to resolved theme changes (explicit choices and live OS updates).
 */
export function subscribeToThemeChanges(listener: ThemeChangeListener): () => void {
  themeListeners.add(listener);
  return () => themeListeners.delete(listener);
}

/**
 * Notify all listeners of a resolved theme change.
 */
function notifyThemeChange(theme: Theme): void {
  themeListeners.forEach((listener) => listener(theme));
}

function readStoredPreferenceRaw(): string | null {
  if (typeof window === "undefined") return null;

  try {
    return browserStorage.readRaw("local", THEME_STORAGE_KEY);
  } catch (e) {
    // Silently fail - localStorage may be disabled
    return null;
  }
}

/**
 * Stored choice, including "system". Missing or unrecognized values are null,
 * which means "follow the OS" without writing anything.
 */
export function getStoredThemePreference(): ThemePreference | null {
  const stored = readStoredPreferenceRaw();
  if (stored === "system" || isExplicitTheme(stored)) return stored;
  return null;
}

/**
 * Explicit stored palette. "system" and a missing value return null so callers
 * can fall through to the live OS palette without treating it as a choice.
 */
export function getStoredTheme(): Theme | null {
  if (isSignedOutPage()) return null;
  const preference = getStoredThemePreference();
  if (!preference || preference === "system") return null;
  return preference;
}

/**
 * Save a theme preference to localStorage.
 * Pass "system" to remember that the OS should keep winning.
 */
export function saveThemeToStorage(theme: ThemePreference): boolean {
  if (typeof window === "undefined") return false;

  try {
    const saved = browserStorage.writeRaw("local", THEME_STORAGE_KEY, theme);
    if (saved) window.dispatchEvent(new CustomEvent(THEME_STORAGE_EVENT));
    return saved;
  } catch (e) {
    // Silently fail - localStorage may be disabled or full
    return false;
  }
}

/**
 * Get system preference for theme.
 * Light systems get "snow" (the pure-white Default theme); dark systems
 * get "dark". Must stay in sync with the inline ThemeScript fallback.
 */
export function getSystemTheme(): Theme {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return "snow";
  }

  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "snow";
}

/** Resolve a preference to the palette that should be on the document. */
export function resolveTheme(preference: ThemePreference | null): Theme {
  if (preference && preference !== "system") return preference;
  return getSystemTheme();
}

const PALETTE_CLASSES = ["dark", "theme-glass", "theme-snow"] as const;

/**
 * Classes a palette puts on <html> under a skin. The upstream skin keeps its
 * four palettes. Clarity and Radix have only light and dark variants (from
 * `effectivePreference`, i.e. snow or dark; the collapse below is
 * a guard), so the upstream palette rules (`.theme-snow`, `.theme-glass`)
 * never mix into them. Must stay in sync with the inline ThemeScript.
 */
export function paletteClasses(theme: Theme, skin: Skin): string[] {
  if (skin !== "deeptutor") return theme === "dark" || theme === "glass" ? ["dark"] : [];
  if (theme === "dark") return ["dark"];
  if (theme === "glass") return ["dark", "theme-glass"];
  if (theme === "snow") return ["theme-snow"];
  return [];
}

/**
 * Apply a resolved palette to the document.
 */
export function applyThemeToDocument(theme: Theme, skin: Skin = readStoredSkin()): void {
  if (typeof document === "undefined") return;

  const html = document.documentElement;

  html.classList.remove(...PALETTE_CLASSES);
  const classes = paletteClasses(theme, skin);
  if (classes.length) html.classList.add(...classes);
}

const CLARITY_PREFERENCE: Record<ClarityAppearance, ThemePreference> = {
  system: "system",
  light: "snow",
  dark: "dark",
};

/**
 * The current skin's browser-local appearance (Clarity / Radix), or the
 * upstream skin's browser-local palette.
 * The account `theme` is never read here.
 */
export function effectivePreference(skin: Skin = readStoredSkin()): ThemePreference | null {
  if (isSignedOutPage()) return "system";
  if (skin !== "deeptutor") return CLARITY_PREFERENCE[readClarityAppearance(skin)];
  return getStoredThemePreference();
}

/** Repaint the document for the current skin and its preference. */
function repaint(skin: Skin = readStoredSkin()): Theme {
  if (isSignedOutPage()) skin = "clarity";
  const preference = effectivePreference(skin);
  const resolved = resolveTheme(preference);
  applyThemeToDocument(resolved, skin);
  syncSystemThemeSubscription(preference);
  notifyThemeChange(resolved);
  return resolved;
}

/**
 * Store a skin and repaint the light/dark classes for it. Also used when
 * another tab changed the skin (`store: false`).
 */
export function setSkinPreference(skin: Skin, { store = true } = {}): void {
  if (store) setSkin(skin);
  else applySkinToDocument(skin);
  repaint(skin);
}

/** Store a light/dark skin's browser-local choice and repaint. */
export function setClarityAppearance(
  mode: ClarityAppearance,
  skin: "clarity" | "radix" = "clarity",
): void {
  writeClarityAppearance(mode, skin);
  repaint();
}

function detachSystemThemeListener(): void {
  if (systemMedia && systemMediaHandler) {
    systemMedia.removeEventListener("change", systemMediaHandler);
  }
  systemMedia = null;
  systemMediaHandler = null;
}

/**
 * Subscribe while the preference follows the OS. Explicit palettes detach.
 * Rebinding replaces any previous listener so a new matchMedia mock or a
 * preference change cannot stack handlers.
 */
function syncSystemThemeSubscription(preference: ThemePreference | null): void {
  detachSystemThemeListener();
  if (!followsSystem(preference)) return;
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return;
  }

  const media = window.matchMedia("(prefers-color-scheme: dark)");
  const onChange = (event: MediaQueryListEvent) => {
    if (!followsSystem(effectivePreference())) {
      detachSystemThemeListener();
      return;
    }
    const next: Theme = event.matches ? "dark" : "snow";
    applyThemeToDocument(next, isSignedOutPage() ? "clarity" : readStoredSkin());
    notifyThemeChange(next);
  };
  media.addEventListener("change", onChange);
  systemMedia = media;
  systemMediaHandler = onChange;
}

/**
 * Initialize theme on app startup.
 * Priority: explicit localStorage palette > live system preference.
 * A missing value follows the OS and is not written back.
 */
export function initializeTheme(): Theme {
  const skin = isSignedOutPage() ? "clarity" : initializeSkin();
  if (isSignedOutPage()) applySkinToDocument(skin);
  const preference = effectivePreference(skin);
  const resolved = resolveTheme(preference);
  applyThemeToDocument(resolved, skin);
  syncSystemThemeSubscription(preference);
  return resolved;
}

/**
 * Set the browser-local palette preference and persist it.
 * "system" is stored as the choice itself; the document gets the live palette.
 * Under Clarity or Radix the document keeps the skin's own appearance.
 */
export function setTheme(theme: ThemePreference): void {
  const saved = saveThemeToStorage(theme);
  if (!saved && readStoredSkin() === "deeptutor") {
    // Storage is unavailable: still paint the choice for this page load.
    const resolved = resolveTheme(theme);
    applyThemeToDocument(resolved, "deeptutor");
    syncSystemThemeSubscription(theme);
    notifyThemeChange(resolved);
    return;
  }
  repaint();
}
