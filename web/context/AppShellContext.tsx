// Modified by the Gradus project, 2026.
"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { usePathname } from "next/navigation";
import { apiFetch, apiUrl } from "@/core/http/client";
import {
  getStoredTheme,
  getSystemTheme,
  initializeTheme,
  setTheme as applyThemePreference,
  subscribeToThemeChanges,
  type Theme,
} from "@/lib/theme";
import {
  ACTIVE_SESSION_EVENT,
  ACTIVE_SESSION_STORAGE_KEY,
  CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY,
  CODE_BLOCK_SETTINGS_EVENT,
  CODE_BLOCK_THEME_STORAGE_KEY,
  CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY,
  DEFAULT_CODE_BLOCK_SHOW_LINE_NUMBERS,
  DEFAULT_CODE_BLOCK_THEME,
  DEFAULT_CODE_BLOCK_WRAP_LONG_LINES,
  LANGUAGE_EVENT,
  LANGUAGE_STORAGE_KEY,
  RESPONSE_LANGUAGE_EVENT,
  RESPONSE_LANGUAGE_STORAGE_KEY,
  hasStoredLanguage,
  SIDEBAR_COLLAPSED_EVENT,
  SIDEBAR_COLLAPSED_STORAGE_KEY,
  normalizeCodeBlockShowLineNumbers,
  normalizeCodeBlockTheme,
  normalizeCodeBlockWrapLongLines,
  normalizeLanguage,
  readBrowserLanguagePreference,
  resolveResponseLanguage,
  readStoredActiveSessionId,
  readStoredCodeBlockShowLineNumbers,
  readStoredCodeBlockTheme,
  readStoredCodeBlockWrapLongLines,
  readStoredLanguage,
  writeStoredResponseLanguage,
  readStoredSidebarCollapsed,
  writeStoredActiveSessionId,
  writeStoredCodeBlockShowLineNumbers,
  writeStoredCodeBlockTheme,
  writeStoredCodeBlockWrapLongLines,
  writeStoredLanguage,
  writeStoredSidebarCollapsed,
  type AppLanguage,
  type LanguageWriteSource,
} from "@/context/app-shell-storage";
import { fetchAuthStatus } from "@/lib/auth";
import {
  recoveryPrincipal,
  RECOVERY_PRINCIPAL_CHANGED,
} from "@/core/account/recovery-principal";
import {
  DEFAULT_LEARNING_DISPLAY,
  CONTENT_LINE_SPACING,
  LEARNING_DISPLAY_APPLIED,
  normalizeLearningDisplay,
  type LearningDisplay,
} from "@/lib/learning-display";
import { isAppLanguage } from "@/i18n/languages";

interface AppShellContextValue {
  theme: Theme;
  setTheme: (theme: Theme) => void;
  language: AppLanguage;
  languageReady: boolean;
  setLanguage: (language: AppLanguage) => void;
  activeSessionId: string | null;
  setActiveSessionId: (sessionId: string | null) => void;
  sidebarCollapsed: boolean;
  setSidebarCollapsed: (collapsed: boolean) => void;
  sidebarAutoCollapsed: boolean;
  setSidebarAutoCollapsed: (collapsed: boolean) => void;
  codeBlockTheme: string;
  setCodeBlockTheme: (theme: string) => void;
  codeBlockShowLineNumbers: boolean;
  setCodeBlockShowLineNumbers: (show: boolean) => void;
  codeBlockWrapLongLines: boolean;
  setCodeBlockWrapLongLines: (wrap: boolean) => void;
}

export const AppShellContext = createContext<AppShellContextValue | null>(null);

export function AppShellProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [theme, setThemeState] = useState<Theme>(() => {
    return getStoredTheme() ?? getSystemTheme();
  });
  // Always start with "en" to match SSR; hydrate from localStorage after mount
  const [language, setLanguageState] = useState<AppLanguage>("en");
  const [languageReady, setLanguageReady] = useState(false);
  const [activeSessionId, setActiveSessionIdState] = useState<string | null>(
    () => readStoredActiveSessionId(),
  );
  // Always start expanded to match SSR; hydrate from localStorage after mount
  const [sidebarCollapsed, setSidebarCollapsedState] = useState<boolean>(false);
  // A transient collapse used by a screen that wants the rail out of the way
  // (the full-page reader) without rewriting the learner's saved preference.
  const [sidebarAutoCollapsed, setSidebarAutoCollapsedState] =
    useState<boolean>(false);
  // Code block settings - start with defaults, hydrate from localStorage after mount
  const [codeBlockTheme, setCodeBlockThemeState] = useState<string>(
    DEFAULT_CODE_BLOCK_THEME,
  );
  const [codeBlockShowLineNumbers, setCodeBlockShowLineNumbersState] =
    useState<boolean>(DEFAULT_CODE_BLOCK_SHOW_LINE_NUMBERS);
  const [codeBlockWrapLongLines, setCodeBlockWrapLongLinesState] =
    useState<boolean>(DEFAULT_CODE_BLOCK_WRAP_LONG_LINES);

  const [learningDisplay, setLearningDisplay] = useState(
    DEFAULT_LEARNING_DISPLAY,
  );
  // Incremented on user/external language preference writes so a slow startup
  // /api/settings/ui response cannot clobber edits made after the 1.5s gate.
  const languageWriteVersionRef = useRef(0);

  useEffect(() => {
    let generation = 0;
    let alive = true;
    const reload = async () => {
      const request = ++generation;
      setLearningDisplay(DEFAULT_LEARNING_DISPLAY);
      // The existing auth boundary is authoritative, including cross-tab logout.
      const owner = recoveryPrincipal();
      if (!owner) return;
      try {
        const response = await apiFetch(apiUrl("/api/settings/display"), {
          skipAuthRedirect: true,
        });
        if (!response.ok) return;
        const payload = await response.json();
        if (alive && request === generation && recoveryPrincipal() === owner) {
          setLearningDisplay(normalizeLearningDisplay(payload));
        }
      } catch {
        /* Offline: retain defaults, never another account's preferences. */
      }
    };
    const onBoundary = () => {
      void reload();
    };
    const onApplied = (event: Event) => {
      const detail = (
        event as CustomEvent<{
          preferences: LearningDisplay;
          principal: string | null;
        }>
      ).detail;
      if (!recoveryPrincipal() || detail?.principal !== recoveryPrincipal())
        return;
      // A successful Apply supersedes any in-flight bootstrap response.
      generation += 1;
      setLearningDisplay(normalizeLearningDisplay(detail.preferences));
    };
    window.addEventListener(RECOVERY_PRINCIPAL_CHANGED, onBoundary);
    window.addEventListener(LEARNING_DISPLAY_APPLIED, onApplied);
    if (recoveryPrincipal()) void reload();
    else void fetchAuthStatus();
    return () => {
      alive = false;
      generation += 1;
      window.removeEventListener(RECOVERY_PRINCIPAL_CHANGED, onBoundary);
      window.removeEventListener(LEARNING_DISPLAY_APPLIED, onApplied);
    };
  }, []);

  useEffect(() => {
    const root = document.documentElement;
    root.style.setProperty(
      "--learning-font-scale",
      String(learningDisplay.content_font_scale / 100),
    );
    root.style.setProperty(
      "--learning-line-height",
      String(CONTENT_LINE_SPACING[learningDisplay.content_line_spacing]),
    );
    return () => {
      root.style.removeProperty("--learning-font-scale");
      root.style.removeProperty("--learning-line-height");
    };
  }, [learningDisplay]);

  useEffect(() => {
    // Hydrate client-only preferences after SSR-safe first render.
    setSidebarCollapsedState(readStoredSidebarCollapsed());
    setCodeBlockThemeState(readStoredCodeBlockTheme());
    setCodeBlockShowLineNumbersState(readStoredCodeBlockShowLineNumbers());
    setCodeBlockWrapLongLinesState(readStoredCodeBlockWrapLongLines());
  }, []);

  useEffect(() => {
    // Languages are account preferences, not a browser-wide default. The
    // pre-session read also reports whether the account has ever chosen one:
    //   * anonymous pages follow navigator.languages and write nothing, so a
    //     login visit cannot pre-empt the account bootstrap;
    //   * an authenticated account with no choice gets navigator.languages
    //     persisted through the normal settings API once;
    //   * a configured account is authoritative, so another account's stale
    //     browser cache can never override it.
    let alive = true;
    let generation = 0;
    let activeController: AbortController | null = null;

    // On first mount the cache most likely belongs to this same browser and
    // account, so paint it immediately. After a principal change it belongs to
    // whoever was logged in before; the browser's own language is the better
    // placeholder until the new account's preference arrives.
    const hydrate = (useCache: boolean) => {
      if (useCache && hasStoredLanguage()) {
        setLanguageState(readStoredLanguage());
        return;
      }
      setLanguageState(readBrowserLanguagePreference().language);
    };

    const run = async (useCache: boolean) => {
      const request = ++generation;
      const writeVersion = languageWriteVersionRef.current;
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;
      hydrate(useCache);

      let fallbackTimer: ReturnType<typeof setTimeout> | undefined;
      try {
        fallbackTimer = setTimeout(() => {
          // Do not abort the in-flight request: only unblock rendering, then
          // let the late server response reconcile cache and UI when it lands.
          if (alive && request === generation) setLanguageReady(true);
        }, 1_500);
        const response = await apiFetch(apiUrl("/api/settings/ui"), {
          signal: controller.signal,
          skipAuthRedirect: true,
        });
        if (!response.ok) return;
        const payload = (await response.json()) as {
          authenticated?: unknown;
          language_configured?: unknown;
          language?: unknown;
          response_language?: unknown;
        };
        if (
          !alive ||
          request !== generation ||
          writeVersion !== languageWriteVersionRef.current
        ) {
          return;
        }

        // Older backends have no metadata; preserve their adoption behaviour.
        const authenticated = payload.authenticated !== false;
        if (!authenticated) {
          setLanguageState(readBrowserLanguagePreference().language);
          return;
        }

        const configured = payload.language_configured !== false;
        if (configured) {
          if (!isAppLanguage(payload.language)) return;
          writeStoredLanguage(payload.language, { source: "hydrate" });
          writeStoredResponseLanguage(
            resolveResponseLanguage(
              typeof payload.response_language === "string"
                ? payload.response_language
                : null,
              payload.language,
            ),
            { source: "hydrate" },
          );
          setLanguageState(payload.language);
          return;
        }

        const browser = readBrowserLanguagePreference();
        writeStoredLanguage(browser.language, { source: "hydrate" });
        writeStoredResponseLanguage(browser.responseLanguage, {
          source: "hydrate",
        });
        setLanguageState(browser.language);
        void apiFetch(apiUrl("/api/settings/ui"), {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            language: browser.language,
            response_language: browser.responseLanguage,
          }),
          skipAuthRedirect: true,
        }).catch(() => {
          // Next load sees the account is still unconfigured and retries.
        });
      } catch {
        // Offline: the browser/cache value already applied above is the best
        // available answer.
      } finally {
        if (fallbackTimer) clearTimeout(fallbackTimer);
        if (alive && request === generation) setLanguageReady(true);
      }
    };

    void run(true);
    const onPrincipalChanged = () => void run(false);
    window.addEventListener(RECOVERY_PRINCIPAL_CHANGED, onPrincipalChanged);
    return () => {
      alive = false;
      generation += 1;
      activeController?.abort();
      window.removeEventListener(
        RECOVERY_PRINCIPAL_CHANGED,
        onPrincipalChanged,
      );
    };
  }, []);

  useEffect(() => {
    // ThemeScript paints before hydration. This starts the live
    // prefers-color-scheme listener when the choice is system or unset.
    setThemeState(initializeTheme());
  }, [pathname]);

  useEffect(() => {
    return subscribeToThemeChanges((nextTheme) => {
      setThemeState(nextTheme);
    });
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;

    const onStorage = (event: StorageEvent) => {
      if (event.key === LANGUAGE_STORAGE_KEY) {
        languageWriteVersionRef.current += 1;
        setLanguageState(normalizeLanguage(event.newValue));
      }
      if (event.key === RESPONSE_LANGUAGE_STORAGE_KEY) {
        languageWriteVersionRef.current += 1;
      }
      if (event.key === ACTIVE_SESSION_STORAGE_KEY) {
        setActiveSessionIdState(event.newValue);
      }
      if (event.key === SIDEBAR_COLLAPSED_STORAGE_KEY) {
        setSidebarCollapsedState(event.newValue === "1");
      }
      if (event.key === CODE_BLOCK_THEME_STORAGE_KEY) {
        setCodeBlockThemeState(normalizeCodeBlockTheme(event.newValue));
      }
      if (event.key === CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY) {
        setCodeBlockShowLineNumbersState(
          normalizeCodeBlockShowLineNumbers(event.newValue),
        );
      }
      if (event.key === CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY) {
        setCodeBlockWrapLongLinesState(
          normalizeCodeBlockWrapLongLines(event.newValue),
        );
      }
    };

    const onLanguage = (event: Event) => {
      const detail = (
        event as CustomEvent<{
          language?: AppLanguage;
          source?: LanguageWriteSource;
        }>
      ).detail;
      if (detail?.source !== "hydrate") {
        languageWriteVersionRef.current += 1;
      }
      setLanguageState(normalizeLanguage(detail?.language));
    };

    const onResponseLanguage = (event: Event) => {
      const detail = (
        event as CustomEvent<{ source?: LanguageWriteSource }>
      ).detail;
      if (detail?.source !== "hydrate") {
        languageWriteVersionRef.current += 1;
      }
    };

    const onActiveSession = (event: Event) => {
      const detail = (event as CustomEvent<{ sessionId?: string | null }>)
        .detail;
      setActiveSessionIdState(detail?.sessionId ?? null);
    };

    const onSidebarCollapsed = (event: Event) => {
      const detail = (event as CustomEvent<{ collapsed?: boolean }>).detail;
      setSidebarCollapsedState(Boolean(detail?.collapsed));
    };

    const onCodeBlockSettings = (event: Event) => {
      const detail = (
        event as CustomEvent<{
          codeBlockTheme?: string;
          codeBlockShowLineNumbers?: boolean;
          codeBlockWrapLongLines?: boolean;
        }>
      ).detail;

      if (detail?.codeBlockTheme !== undefined) {
        setCodeBlockThemeState(normalizeCodeBlockTheme(detail.codeBlockTheme));
      }
      if (detail?.codeBlockShowLineNumbers !== undefined) {
        setCodeBlockShowLineNumbersState(
          Boolean(detail.codeBlockShowLineNumbers),
        );
      }
      if (detail?.codeBlockWrapLongLines !== undefined) {
        setCodeBlockWrapLongLinesState(Boolean(detail.codeBlockWrapLongLines));
      }
    };

    window.addEventListener("storage", onStorage);
    window.addEventListener(LANGUAGE_EVENT, onLanguage);
    window.addEventListener(RESPONSE_LANGUAGE_EVENT, onResponseLanguage);
    window.addEventListener(ACTIVE_SESSION_EVENT, onActiveSession);
    window.addEventListener(SIDEBAR_COLLAPSED_EVENT, onSidebarCollapsed);
    window.addEventListener(CODE_BLOCK_SETTINGS_EVENT, onCodeBlockSettings);

    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener(LANGUAGE_EVENT, onLanguage);
      window.removeEventListener(RESPONSE_LANGUAGE_EVENT, onResponseLanguage);
      window.removeEventListener(ACTIVE_SESSION_EVENT, onActiveSession);
      window.removeEventListener(SIDEBAR_COLLAPSED_EVENT, onSidebarCollapsed);
      window.removeEventListener(
        CODE_BLOCK_SETTINGS_EVENT,
        onCodeBlockSettings,
      );
    };
  }, []);

  const setTheme = useCallback((nextTheme: Theme) => {
    applyThemePreference(nextTheme);
    setThemeState(nextTheme);
  }, []);

  const setLanguage = useCallback((nextLanguage: AppLanguage) => {
    languageWriteVersionRef.current += 1;
    writeStoredLanguage(nextLanguage);
    setLanguageState(nextLanguage);
    setLanguageReady(true);
  }, []);

  const setActiveSessionId = useCallback((sessionId: string | null) => {
    writeStoredActiveSessionId(sessionId);
    setActiveSessionIdState(sessionId);
  }, []);

  const setSidebarCollapsed = useCallback((collapsed: boolean) => {
    // The learner taking the rail into their own hands ends the transient
    // override; otherwise a manual expand during reading would do nothing.
    setSidebarAutoCollapsedState(false);
    writeStoredSidebarCollapsed(collapsed);
    setSidebarCollapsedState(collapsed);
  }, []);

  const setSidebarAutoCollapsed = useCallback((collapsed: boolean) => {
    setSidebarAutoCollapsedState(collapsed);
  }, []);

  const setCodeBlockTheme = useCallback((nextTheme: string) => {
    const normalizedTheme = normalizeCodeBlockTheme(nextTheme);
    writeStoredCodeBlockTheme(normalizedTheme);
    setCodeBlockThemeState(normalizedTheme);
  }, []);

  const setCodeBlockShowLineNumbers = useCallback((show: boolean) => {
    writeStoredCodeBlockShowLineNumbers(show);
    setCodeBlockShowLineNumbersState(show);
  }, []);

  const setCodeBlockWrapLongLines = useCallback((wrap: boolean) => {
    writeStoredCodeBlockWrapLongLines(wrap);
    setCodeBlockWrapLongLinesState(wrap);
  }, []);

  const value = useMemo<AppShellContextValue>(
    () => ({
      theme,
      setTheme,
      language,
      languageReady,
      setLanguage,
      activeSessionId,
      setActiveSessionId,
      sidebarCollapsed: sidebarCollapsed || sidebarAutoCollapsed,
      setSidebarCollapsed,
      sidebarAutoCollapsed,
      setSidebarAutoCollapsed,
      codeBlockTheme,
      setCodeBlockTheme,
      codeBlockShowLineNumbers,
      setCodeBlockShowLineNumbers,
      codeBlockWrapLongLines,
      setCodeBlockWrapLongLines,
    }),
    [
      activeSessionId,
      codeBlockShowLineNumbers,
      codeBlockTheme,
      codeBlockWrapLongLines,
      language,
      languageReady,
      setActiveSessionId,
      setCodeBlockShowLineNumbers,
      setCodeBlockTheme,
      setCodeBlockWrapLongLines,
      setLanguage,
      setSidebarAutoCollapsed,
      setSidebarCollapsed,
      setTheme,
      sidebarAutoCollapsed,
      sidebarCollapsed,
      theme,
    ],
  );

  return (
    <AppShellContext.Provider value={value}>
      {children}
    </AppShellContext.Provider>
  );
}

export function useAppShell() {
  const context = useContext(AppShellContext);
  if (!context) {
    throw new Error("useAppShell must be used inside AppShellProvider");
  }
  return context;
}
