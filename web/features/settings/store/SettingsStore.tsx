"use client";
// Modified by the Gradus project, 2026.

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useRouter } from "next/navigation";
import { useTranslation } from "react-i18next";

import {
  recoveryPrincipal,
  RECOVERY_PRINCIPAL_CHANGED,
} from "@/core/account/recovery-principal";
import {
  DEFAULT_LEARNING_DISPLAY,
  normalizeLearningDisplay,
  publishLearningDisplay,
  type LearningDisplay,
} from "@/lib/learning-display";

import type { CodeBlockThemeId } from "@/components/common/code-block-themes";
import {
  isResponseLanguage,
  normalizeCodeBlockTheme,
  writeStoredCodeBlockShowLineNumbers,
  writeStoredCodeBlockTheme,
  writeStoredCodeBlockWrapLongLines,
  writeStoredLanguage,
  writeStoredResponseLanguage,
  type ResponseLanguage,
} from "@/context/app-shell-storage";
import { useAppShell } from "@/context/AppShellContext";
import { useStoredThemePreference } from "@/hooks/useSkin";
import { apiFetch, apiUrl } from "@/core/http/client";
import { invalidateLLMOptionsCache } from "@/lib/llm-options";
import { createSerialQueue } from "@/lib/serial-queue";
import {
  getStoredThemePreference,
  isThemePreference,
  setTheme as applyThemePreference,
} from "@/lib/theme";
import {
  modelTestKey,
  modelTestFingerprint,
  type ModelTestState,
} from "@/lib/model-settings";
import {
  reconcileRegistrySave,
  type RegistryEdit,
} from "@/lib/provider-registry";
import { browserStorage } from "@/shared/storage";
import type { AppLanguage } from "@/i18n/init";
import { isAppLanguage } from "@/i18n/languages";

import {
  type ServiceName,
  type CatalogModel,
  type LlmContextWindowDetection,
  type CatalogProfile,
  type ConnectionTarget,
  type Catalog,
  type ProviderOption,
  type TaskKindInfo,
} from "@/lib/model-catalog-types";
export { CONNECTABLE_SERVICES } from "@/lib/model-catalog-types";
export type {
  ProviderRef,
  Discovery,
  ServiceName,
  ModelCapabilities,
  ModelCapabilityKey,
  ApiFormat,
  CatalogModel,
  LlmContextWindowDetection,
  CatalogProfile,
  CatalogService,
  CatalogTaskOverride,
  TaskKindInfo,
  CatalogConnection,
  ConnectionTargetService,
  ConnectionTarget,
  Catalog,
  ProviderOption,
} from "@/lib/model-catalog-types";

// ─── Domain types ─────────────────────────────────────────────────────────

export type UiSettings = LearningDisplay & {
  theme: "system" | "light" | "dark" | "glass" | "snow";
  language: AppLanguage;
  response_language: ResponseLanguage;
  code_block_theme: string;
  code_block_show_line_numbers: boolean;
  code_block_wrap_long_lines: boolean;
};

export {
  RESPONSE_LANGUAGE_OPTIONS,
  type ResponseLanguageOption,
} from "./response-language-options";

type CodeBlockUiSettings = Pick<
  UiSettings,
  | "code_block_theme"
  | "code_block_show_line_numbers"
  | "code_block_wrap_long_lines"
>;

type UiSettingsPatch = Partial<UiSettings>;

/**
 * Drop theme from anything the settings store stages or writes. The palette is
 * browser-local; the account field is only a one-time seed.
 */
function withoutThemePreference<T extends { theme?: unknown }>(
  ui: T,
): Omit<T, "theme"> {
  const { theme: _theme, ...rest } = ui;
  return rest;
}

export function syncLoadedCodeBlockSettingsToAppShell(
  ui: Partial<CodeBlockUiSettings>,
): CodeBlockUiSettings {
  const normalized = {
    code_block_theme: normalizeCodeBlockTheme(ui.code_block_theme),
    code_block_show_line_numbers:
      ui.code_block_show_line_numbers === true ||
      String(ui.code_block_show_line_numbers).toLowerCase() === "true",
    code_block_wrap_long_lines:
      ui.code_block_wrap_long_lines === true ||
      String(ui.code_block_wrap_long_lines).toLowerCase() === "true",
  };

  writeStoredCodeBlockTheme(normalized.code_block_theme);
  writeStoredCodeBlockShowLineNumbers(normalized.code_block_show_line_numbers);
  writeStoredCodeBlockWrapLongLines(normalized.code_block_wrap_long_lines);

  return normalized;
}

export async function persistUiSettingsPatch(
  patch: UiSettingsPatch,
  fetcher: typeof apiFetch = apiFetch,
): Promise<Partial<UiSettings> | null> {
  const body = withoutThemePreference(patch);
  const response = await fetcher(apiUrl("/api/settings/ui"), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    let detail = "";
    try {
      const payload = (await response.json()) as { detail?: unknown };
      if (typeof payload.detail === "string") detail = payload.detail;
    } catch {
      // Ignore non-JSON error body.
    }
    throw new Error(detail || `HTTP ${response.status}`);
  }
  try {
    return (await response.json()) as Partial<UiSettings> | null;
  } catch {
    return null;
  }
}

export type SystemStatus = {
  backend: { status: string; timestamp: string };
  llm: { status: string; model?: string; error?: string };
  embeddings: { status: string; model?: string; error?: string };
  search: { status: string; provider?: string; error?: string };
};

export type EmbeddingCapabilities = {
  detected_dim?: number;
  default_dim?: number;
  supported_dimensions?: number[];
  supports_variable_dimensions?: boolean;
  model_known?: boolean;
  active_dim?: number;
  active_dim_source?: string;
};

export type DiagnosticsResult = {
  state: "success" | "failed";
  message: string;
  profileId: string | null;
  modelId: string | null;
};

export type ServiceReadiness =
  "not_configured" | "untested" | "passed" | "failed";

type SettingsPayload = {
  ui: UiSettings;
  catalog?: Catalog;
  providers?: Record<ServiceName, ProviderOption[]>;
  connection_targets?: ConnectionTarget[];
  task_kinds?: TaskKindInfo[];
};

const DIAGNOSTICS_RESULTS_KEY = "deeptutor.settings.diagnosticsResults.v1";

// ─── Tour ──────────────────────────────────────────────────────────────────
//
// The tour now spans routes — each step names the sub-page it lives on so the
// controller can navigate there before the spotlight resolves a target. Adding
// a new step is a matter of pushing onto this list; the overlay reads the
// target via ``data-tour=""`` after the page has rendered.

export type TourStep = {
  target: string;
  route: string;
  titleKey: string;
  descKey: string;
};

// The walk now runs down the settings navigator, which is on screen for
// every route, so each step points at the first row of a group rather than
// at a hub block that no longer exists. The overlay resolves the
// ``data-tour`` target after the page renders.
export const TOUR_STEPS: TourStep[] = [
  {
    target: "tour-status",
    route: "/settings/status",
    titleKey: "settingsTour.status.title",
    descKey: "settingsTour.status.desc",
  },
  {
    target: "tour-page-heading",
    route: "/settings/appearance",
    titleKey: "settingsTour.appearance.title",
    descKey: "settingsTour.appearance.desc",
  },
  {
    target: "tour-page-heading",
    route: "/settings/network",
    titleKey: "settingsTour.network.title",
    descKey: "settingsTour.network.desc",
  },
  {
    target: "tour-page-heading",
    route: "/settings/llm",
    titleKey: "settingsTour.models.title",
    descKey: "settingsTour.models.desc",
  },
  {
    target: "tour-page-heading",
    route: "/settings/knowledge",
    titleKey: "settingsTour.knowledge.title",
    descKey: "settingsTour.knowledge.desc",
  },
];

// ─── Helpers ───────────────────────────────────────────────────────────────

export function cloneCatalog(catalog: Catalog): Catalog {
  return JSON.parse(JSON.stringify(catalog)) as Catalog;
}

/** TTS/STT share the catalog shape but configure audio providers. */
export function voiceService(service: ServiceName): boolean {
  return service === "tts" || service === "stt";
}

/** Services whose model entry should prefill from the provider's default model. */
function prefillsDefaultModel(service: ServiceName): boolean {
  return voiceService(service);
}

export function defaultCatalog(): Catalog {
  return {
    version: 1,
    connections: [],
    services: {
      llm: { active_profile_id: null, active_model_id: null, profiles: [] },
      task: {
        active_profile_id: null,
        active_model_id: null,
        profiles: [],
      },
      embedding: {
        active_profile_id: null,
        active_model_id: null,
        profiles: [],
      },
      search: { active_profile_id: null, profiles: [] },
      tts: { active_profile_id: null, active_model_id: null, profiles: [] },
      stt: { active_profile_id: null, active_model_id: null, profiles: [] },
    },
  };
}

export function getActiveProfile(
  catalog: Catalog,
  serviceName: ServiceName,
): CatalogProfile | null {
  const service = catalog.services[serviceName];
  return (
    service.profiles.find(
      (profile) => profile.id === service.active_profile_id,
    ) ??
    service.profiles[0] ??
    null
  );
}

export function getActiveModel(
  catalog: Catalog,
  serviceName: ServiceName,
): CatalogModel | null {
  if (serviceName === "search") return null;
  const service = catalog.services[serviceName];
  const profile = getActiveProfile(catalog, serviceName);
  if (!profile) return null;
  return (
    profile.models.find((model) => model.id === service.active_model_id) ??
    profile.models[0] ??
    null
  );
}

export function serviceConfigured(
  catalog: Catalog,
  serviceName: ServiceName,
): boolean {
  return serviceName === "search"
    ? Boolean(getActiveProfile(catalog, serviceName)?.provider)
    : Boolean(getActiveModel(catalog, serviceName)?.model);
}

export function currentDiagnosticsResult(
  catalog: Catalog,
  serviceName: ServiceName,
  diagnosticsResults: Partial<Record<ServiceName, DiagnosticsResult>>,
): DiagnosticsResult | null {
  const service = catalog.services[serviceName];
  const diagnostics = diagnosticsResults[serviceName];
  if (!diagnostics) return null;
  const profileId = service.active_profile_id ?? null;
  const modelId =
    serviceName === "search" ? null : (service.active_model_id ?? null);
  return diagnostics.profileId === profileId && diagnostics.modelId === modelId
    ? diagnostics
    : null;
}

export function serviceReadiness(
  catalog: Catalog,
  serviceName: ServiceName,
  diagnosticsResults: Partial<Record<ServiceName, DiagnosticsResult>>,
): ServiceReadiness {
  if (!serviceConfigured(catalog, serviceName)) return "not_configured";
  const diagnostics = currentDiagnosticsResult(
    catalog,
    serviceName,
    diagnosticsResults,
  );
  if (diagnostics?.state === "failed") return "failed";
  if (diagnostics?.state === "success") return "passed";
  return "untested";
}

function readStoredDiagnosticsResults(): Partial<
  Record<ServiceName, DiagnosticsResult>
> {
  if (typeof window === "undefined") return {};
  try {
    const parsed = JSON.parse(
      browserStorage.readRaw("session", DIAGNOSTICS_RESULTS_KEY) || "{}",
    ) as Partial<Record<ServiceName, DiagnosticsResult>>;
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

// ─── Context ───────────────────────────────────────────────────────────────

export type SettingsContextValue = {
  // State
  catalog: Catalog;
  status: SystemStatus | null;
  providers: Record<ServiceName, ProviderOption[]>;
  catalogEditable: boolean | null;
  settingsLoading: boolean;
  settingsError: string | null;
  reloadSettings: () => Promise<void>;
  theme: UiSettings["theme"];
  language: UiSettings["language"];
  responseLanguage: UiSettings["response_language"];
  codeBlockTheme: UiSettings["code_block_theme"];
  codeBlockShowLineNumbers: UiSettings["code_block_show_line_numbers"];
  codeBlockWrapLongLines: UiSettings["code_block_wrap_long_lines"];
  contentFontScale: LearningDisplay["content_font_scale"];
  contentLineSpacing: LearningDisplay["content_line_spacing"];

  // UI prefs (write-through to server + browser storage)
  updateTheme: (next: UiSettings["theme"]) => Promise<void>;
  updateLanguage: (next: UiSettings["language"]) => Promise<void>;
  updateResponseLanguage: (
    next: UiSettings["response_language"],
  ) => Promise<void>;
  updateCodeBlockTheme: (next: CodeBlockThemeId) => Promise<void>;
  updateCodeBlockShowLineNumbers: (next: boolean) => Promise<void>;
  updateCodeBlockWrapLongLines: (next: boolean) => Promise<void>;
  updateContentFontScale: (
    next: LearningDisplay["content_font_scale"],
  ) => Promise<void>;
  updateContentLineSpacing: (
    next: LearningDisplay["content_line_spacing"],
  ) => Promise<void>;
  resetLearningText: () => Promise<void>;

  // Connections + task models metadata
  connectionTargets: ConnectionTarget[];
  /** The calls Gradus makes on its own, in the order the backend lists them. */
  taskKinds: TaskKindInfo[];
  llmContextDetection: LlmContextWindowDetection | null;

  // Immediate registry persistence
  saveRegistry: (edit: RegistryEdit) => Promise<boolean>;
  /**
   * The same save with the backend's refusal preserved, so a per-row editor can
   * say why it failed instead of only turning a spinner off. `saveRegistry`
   * stays the boolean shorthand callers expect.
   */
  saveRegistryWithStatus: (
    edit: RegistryEdit,
  ) => Promise<{ ok: boolean; message: string | null }>;
  /** Latest server-confirmed catalog snapshot, updated before save promises settle. */
  getLatestCatalog?: () => Catalog;

  // Diagnostics
  modelTests: Record<string, ModelTestState>;
  logs: string;
  testRunning: ServiceName | null;
  diagnosticsResults: Partial<Record<ServiceName, DiagnosticsResult>>;
  embeddingCapabilities: EmbeddingCapabilities | null;
  runDetailedTest: (
    service: ServiceName,
    selection?: { profileId: string; modelId?: string },
  ) => Promise<void>;

  // Helpers
  embeddingDefaultDim: (binding?: string) => string;

  // Tour
  tourStepIndex: number;
  startTour: () => void;
  advanceTour: () => void;
  goBackTour: () => void;
  skipTour: () => void;

  // Which leaf is on screen inside a merged category page (models / chat /
  // agents). Null outside of one — the nav falls back to plain pathname
  // matching for every other route.
  activeSection: string | null;
  setActiveSection: (key: string | null) => void;
};

const SettingsContext = createContext<SettingsContextValue | null>(null);

export function useSettings(): SettingsContextValue {
  const ctx = useContext(SettingsContext);
  if (!ctx) {
    throw new Error("useSettings must be used inside <SettingsProvider>");
  }
  return ctx;
}

// ─── Provider ──────────────────────────────────────────────────────────────

function useSerializedPreference<V>(
  initialValue: V,
  applyValue: (value: V) => void,
  persist: (value: V) => Promise<V>,
) {
  const applyRef = useRef(applyValue);
  const persistRef = useRef(persist);
  useEffect(() => {
    applyRef.current = applyValue;
    persistRef.current = persist;
  });

  const valueRef = useRef<V>(initialValue);
  const confirmedRef = useRef<V>(initialValue);
  const opRef = useRef(0);
  const [enqueue] = useState(() => createSerialQueue());

  const syncFromServer = useCallback((value: V) => {
    opRef.current += 1;
    valueRef.current = value;
    confirmedRef.current = value;
  }, []);

  const syncIdle = useCallback((value: V) => {
    if (opRef.current === 0) {
      valueRef.current = value;
      confirmedRef.current = value;
    }
  }, []);

  const update = useCallback(
    async (next: V) => {
      const opId = ++opRef.current;
      valueRef.current = next;
      applyRef.current(next);
      await enqueue(async () => {
        try {
          const confirmed = await persistRef.current(next);
          confirmedRef.current = confirmed;
          if (opRef.current === opId && confirmed !== next) {
            valueRef.current = confirmed;
            applyRef.current(confirmed);
          }
        } catch (err) {
          if (opRef.current === opId && valueRef.current === next) {
            const fallback = confirmedRef.current;
            valueRef.current = fallback;
            applyRef.current(fallback);
          }
          throw err;
        }
      });
    },
    [enqueue],
  );

  const currentOp = useCallback(() => opRef.current, []);

  return { update, syncFromServer, syncIdle, currentOp };
}

export function SettingsProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const router = useRouter();
  // Code-block appearance lives in AppShellContext (the single source of truth,
  // also consumed by RichCodeBlock). Read the values from there and update
  // storage directly while persisting to /api/settings/ui.
  const {
    codeBlockTheme,
    codeBlockShowLineNumbers,
    codeBlockWrapLongLines,
  } = useAppShell();

  const [status, setStatus] = useState<SystemStatus | null>(null);
  // Browser-local palette. The account's value seeds this once when
  // the browser has no choice of its own; after that it is never consulted.
  const theme = useStoredThemePreference() ?? "system";
  // An ownership epoch also rejects Alice → Bob → Alice stale responses.
  const settingsGenerationRef = useRef(0);
  const captureSettingsOwnership = useCallback(() => {
    const owner = recoveryPrincipal();
    const generation = settingsGenerationRef.current;
    return () =>
      generation === settingsGenerationRef.current &&
      owner === recoveryPrincipal();
  }, []);
  const initialSettingsSettledRef = useRef(false);
  const awaitingInitialPrincipalRef = useRef(recoveryPrincipal() === null);
  const displayOwnerRef = useRef<string | null | undefined>(undefined);
  const [learningDisplay, setLearningDisplay] = useState(
    DEFAULT_LEARNING_DISPLAY,
  );
  const [language, setLanguage] = useState<UiSettings["language"]>("en");
  const [responseLanguage, setResponseLanguage] =
    useState<UiSettings["response_language"]>("en");
  const [catalog, setCatalog] = useState<Catalog>(defaultCatalog());
  const catalogRef = useRef(catalog);
  const registrySaveSeqRef = useRef(0);
  const latestAppliedRegistrySeqRef = useRef(0);
  const getLatestCatalog = useCallback(() => catalogRef.current, []);
  const languagePref = useSerializedPreference<UiSettings["language"]>(
    "en",
    (next) => {
      setLanguage(next);
      writeStoredLanguage(next);
    },
    async (next) => {
      const saved = await persistUiSettingsPatch({ language: next });
      return saved && isAppLanguage(saved.language) ? saved.language : next;
    },
  );
  const responseLanguagePref = useSerializedPreference<
    UiSettings["response_language"]
  >(
    "en",
    (next) => {
      setResponseLanguage(next);
      writeStoredResponseLanguage(next);
    },
    async (next) => {
      const saved = await persistUiSettingsPatch({ response_language: next });
      return saved && isResponseLanguage(saved.response_language)
        ? saved.response_language
        : next;
    },
  );
  const codeBlockThemePref = useSerializedPreference<string>(
    normalizeCodeBlockTheme(codeBlockTheme),
    (next) => writeStoredCodeBlockTheme(next),
    async (next) => {
      const saved = await persistUiSettingsPatch({ code_block_theme: next });
      return saved && typeof saved.code_block_theme === "string"
        ? normalizeCodeBlockTheme(saved.code_block_theme)
        : next;
    },
  );
  codeBlockThemePref.syncIdle(normalizeCodeBlockTheme(codeBlockTheme));
  const codeBlockShowLineNumbersPref = useSerializedPreference<boolean>(
    codeBlockShowLineNumbers,
    (next) => writeStoredCodeBlockShowLineNumbers(next),
    async (next) => {
      const saved = await persistUiSettingsPatch({
        code_block_show_line_numbers: next,
      });
      return saved && typeof saved.code_block_show_line_numbers === "boolean"
        ? saved.code_block_show_line_numbers
        : next;
    },
  );
  codeBlockShowLineNumbersPref.syncIdle(codeBlockShowLineNumbers);
  const codeBlockWrapLongLinesPref = useSerializedPreference<boolean>(
    codeBlockWrapLongLines,
    (next) => writeStoredCodeBlockWrapLongLines(next),
    async (next) => {
      const saved = await persistUiSettingsPatch({
        code_block_wrap_long_lines: next,
      });
      return saved && typeof saved.code_block_wrap_long_lines === "boolean"
        ? saved.code_block_wrap_long_lines
        : next;
    },
  );
  codeBlockWrapLongLinesPref.syncIdle(codeBlockWrapLongLines);

  const learningDisplayQueueRef = useRef<ReturnType<
    typeof createSerialQueue
  > | null>(null);
  if (!learningDisplayQueueRef.current) {
    learningDisplayQueueRef.current = createSerialQueue();
  }
  const learningDisplayValueRef = useRef<LearningDisplay>(
    DEFAULT_LEARNING_DISPLAY,
  );
  const confirmedLearningDisplayRef = useRef<LearningDisplay>(
    DEFAULT_LEARNING_DISPLAY,
  );
  const learningDisplayFieldOpRef = useRef<{
    content_font_scale: number;
    content_line_spacing: number;
  }>({
    content_font_scale: 0,
    content_line_spacing: 0,
  });
  const learningDisplayOpCounterRef = useRef(0);
  const [catalogEditable, setCatalogEditable] = useState<boolean | null>(null);
  const [providers, setProviders] = useState<
    Record<ServiceName, ProviderOption[]>
  >({
    llm: [],
    task: [],
    embedding: [],
    search: [],
    tts: [],
    stt: [],
  });
  const [connectionTargets, setConnectionTargets] = useState<
    ConnectionTarget[]
  >([]);
  const [taskKinds, setTaskKinds] = useState<TaskKindInfo[]>([]);
  // Empty string is the "no diagnostics yet" sentinel; the editor renders
  // a localized placeholder when logs is falsy. Don't seed an English
  // literal here — older code did, then read it back via .startsWith.
  const [logs, setLogs] = useState<string>("");
  const [modelTests, setModelTests] = useState<Record<string, ModelTestState>>(
    {},
  );
  const testBusyRef = useRef(false);
  const [testRunning, setTestRunning] = useState<ServiceName | null>(null);
  const [diagnosticsResults, setDiagnosticsResults] = useState<
    Partial<Record<ServiceName, DiagnosticsResult>>
  >(() => readStoredDiagnosticsResults());
  const [llmContextDetection, setLlmContextDetection] =
    useState<LlmContextWindowDetection | null>(null);
  const [embeddingCapabilities, setEmbeddingCapabilities] =
    useState<EmbeddingCapabilities | null>(null);
  const [tourStepIndex, setTourStepIndex] = useState(-1);
  const [activeSection, setActiveSection] = useState<string | null>(null);
  const eventSourceRef = useRef<EventSource | null>(null);

  const [settingsError, setSettingsError] = useState<string | null>(null);

  // Single load step. Kept separate from the mount effect so a "Retry" action
  // can re-run it without remounting the provider.
  const loadSettings = useCallback(async () => {
    const displayOwner = recoveryPrincipal();
    if (displayOwner) awaitingInitialPrincipalRef.current = false;
    const isCurrent = captureSettingsOwnership();
    const startLangOp = languagePref.currentOp();
    const startRespLangOp = responseLanguagePref.currentOp();
    const startCodeThemeOp = codeBlockThemePref.currentOp();
    const startLineNumsOp = codeBlockShowLineNumbersPref.currentOp();
    const startWrapOp = codeBlockWrapLongLinesPref.currentOp();
    const startScaleOp = learningDisplayFieldOpRef.current.content_font_scale;
    const startSpacingOp =
      learningDisplayFieldOpRef.current.content_line_spacing;
    setSettingsError(null);
    let settingsLoaded = false;
    try {
      const settingsResponse = await apiFetch(apiUrl("/api/settings"));
      if (!isCurrent()) return;
      if (!settingsResponse.ok) {
        throw new Error(
          `Settings fetch failed: HTTP ${settingsResponse.status}`,
        );
      }
      const payload = (await settingsResponse.json()) as SettingsPayload;
      if (!isCurrent()) return;
      if (payload.catalog) {
        latestAppliedRegistrySeqRef.current = ++registrySaveSeqRef.current;
        catalogRef.current = payload.catalog;
        setCatalog(payload.catalog);
        setCatalogEditable(true);
      } else {
        setCatalogEditable(false);
      }
      initialSettingsSettledRef.current = true;
      // The account's theme only seeds a browser that has never chosen one.
      // A stored value is the whole truth from then on.
      const storedTheme = getStoredThemePreference();
      const accountTheme = isThemePreference(payload.ui.theme)
        ? payload.ui.theme
        : null;
      if (!storedTheme && accountTheme) {
        applyThemePreference(accountTheme);
      }
      const loadedDisplay = normalizeLearningDisplay(payload.ui);
      if (displayOwner === recoveryPrincipal()) {
        displayOwnerRef.current = displayOwner;
        confirmedLearningDisplayRef.current = loadedDisplay;
        const nextDisplay = { ...learningDisplayValueRef.current };
        if (
          learningDisplayFieldOpRef.current.content_font_scale === startScaleOp
        ) {
          nextDisplay.content_font_scale = loadedDisplay.content_font_scale;
        }
        if (
          learningDisplayFieldOpRef.current.content_line_spacing ===
          startSpacingOp
        ) {
          nextDisplay.content_line_spacing = loadedDisplay.content_line_spacing;
        }
        learningDisplayValueRef.current = nextDisplay;
        setLearningDisplay(nextDisplay);
        publishLearningDisplay(nextDisplay, displayOwner);
      }
      if (languagePref.currentOp() === startLangOp) {
        languagePref.syncFromServer(payload.ui.language);
        setLanguage(payload.ui.language);
        writeStoredLanguage(payload.ui.language, { source: "hydrate" });
      }
      const loadedResponseLanguage =
        payload.ui.response_language ?? payload.ui.language;
      if (responseLanguagePref.currentOp() === startRespLangOp) {
        responseLanguagePref.syncFromServer(loadedResponseLanguage);
        setResponseLanguage(loadedResponseLanguage);
        writeStoredResponseLanguage(loadedResponseLanguage, {
          source: "hydrate",
        });
      }
      if (
        codeBlockThemePref.currentOp() === startCodeThemeOp &&
        codeBlockShowLineNumbersPref.currentOp() === startLineNumsOp &&
        codeBlockWrapLongLinesPref.currentOp() === startWrapOp
      ) {
        const syncedCodeBlock = syncLoadedCodeBlockSettingsToAppShell(
          payload.ui,
        );
        codeBlockThemePref.syncFromServer(syncedCodeBlock.code_block_theme);
        codeBlockShowLineNumbersPref.syncFromServer(
          syncedCodeBlock.code_block_show_line_numbers,
        );
        codeBlockWrapLongLinesPref.syncFromServer(
          syncedCodeBlock.code_block_wrap_long_lines,
        );
      }
      if (payload.providers) setProviders(payload.providers);
      if (payload.connection_targets)
        setConnectionTargets(payload.connection_targets);
      if (payload.task_kinds) setTaskKinds(payload.task_kinds);

      if (!isCurrent()) return;
      settingsLoaded = true;
    } catch (err) {
      if (!isCurrent()) return;
      console.error("Failed to load settings:", err);
      const message = err instanceof Error ? err.message : String(err);
      setSettingsError(message);
      // Resolve the loading gate so the page can render the error UI instead
      // of staying in an infinite skeleton state.
      setCatalogEditable((current) => (current === null ? false : current));
      initialSettingsSettledRef.current = true;
    }
    try {
      const statusResponse = await apiFetch(apiUrl("/api/system/status"));
      if (!isCurrent()) return;
      if (statusResponse.ok) {
        const payload = (await statusResponse.json()) as SystemStatus;
        if (!isCurrent()) return;
        setStatus(payload);
      }
    } catch (err) {
      if (!isCurrent()) return;
      console.error("Failed to load system status:", err);
      // Only surface this when settings itself loaded; otherwise the
      // settings-fetch error already explains the disconnect.
      if (settingsLoaded) {
        setSettingsError(
          (current) =>
            current ??
            (err instanceof Error
              ? t("System status unavailable: {{message}}", {
                  message: err.message,
                })
              : t("System status unavailable.")),
        );
      }
    }
  }, [
    captureSettingsOwnership,
    codeBlockShowLineNumbersPref,
    codeBlockThemePref,
    codeBlockWrapLongLinesPref,
    languagePref,
    responseLanguagePref,
    t,
  ]);
  const loadSettingsRef = useRef(loadSettings);
  loadSettingsRef.current = loadSettings;

  // A language change recreates loadSettings; it must not close an ongoing test.
  useEffect(() => () => eventSourceRef.current?.close(), []);

  useEffect(() => {
    try {
      browserStorage.writeRaw(
        "session",
        DIAGNOSTICS_RESULTS_KEY,
        JSON.stringify(diagnosticsResults),
      );
    } catch {
      // Session storage is an enhancement for cross-route feedback only.
    }
  }, [diagnosticsResults]);

  const updateTheme = useCallback(async (next: UiSettings["theme"]) => {
    // Choose now, in this browser only; never call the account API.
    applyThemePreference(next);
  }, []);

  const updateLanguage = languagePref.update;
  const updateResponseLanguage = responseLanguagePref.update;
  const updateCodeBlockTheme = codeBlockThemePref.update as (
    next: CodeBlockThemeId,
  ) => Promise<void>;
  const updateCodeBlockShowLineNumbers = codeBlockShowLineNumbersPref.update;
  const updateCodeBlockWrapLongLines = codeBlockWrapLongLinesPref.update;

  const updateLearningDisplayPatch = useCallback(
    async (patch: Partial<LearningDisplay>) => {
      const touchesScale = patch.content_font_scale !== undefined;
      const touchesSpacing = patch.content_line_spacing !== undefined;
      const scaleOpId = touchesScale
        ? ++learningDisplayOpCounterRef.current
        : learningDisplayFieldOpRef.current.content_font_scale;
      const spacingOpId = touchesSpacing
        ? ++learningDisplayOpCounterRef.current
        : learningDisplayFieldOpRef.current.content_line_spacing;
      if (touchesScale) {
        learningDisplayFieldOpRef.current.content_font_scale = scaleOpId;
      }
      if (touchesSpacing) {
        learningDisplayFieldOpRef.current.content_line_spacing = spacingOpId;
      }

      const optimistic = normalizeLearningDisplay({
        ...learningDisplayValueRef.current,
        ...patch,
      });
      const owner = displayOwnerRef.current ?? recoveryPrincipal();
      learningDisplayValueRef.current = optimistic;
      setLearningDisplay(optimistic);
      publishLearningDisplay(optimistic, owner);

      await learningDisplayQueueRef.current!(async () => {
        try {
          const saved = await persistUiSettingsPatch(patch);
          const confirmed = normalizeLearningDisplay({
            ...confirmedLearningDisplayRef.current,
            ...(touchesScale ? { content_font_scale: optimistic.content_font_scale } : {}),
            ...(touchesSpacing
              ? { content_line_spacing: optimistic.content_line_spacing }
              : {}),
            ...(saved?.content_font_scale !== undefined
              ? { content_font_scale: saved.content_font_scale }
              : {}),
            ...(saved?.content_line_spacing !== undefined
              ? { content_line_spacing: saved.content_line_spacing }
              : {}),
          });
          confirmedLearningDisplayRef.current = confirmed;

          const nextDisplay = { ...learningDisplayValueRef.current };
          let changed = false;
          if (
            (touchesScale || saved?.content_font_scale !== undefined) &&
            learningDisplayFieldOpRef.current.content_font_scale === scaleOpId &&
            nextDisplay.content_font_scale !== confirmed.content_font_scale
          ) {
            nextDisplay.content_font_scale = confirmed.content_font_scale;
            changed = true;
          }
          if (
            (touchesSpacing || saved?.content_line_spacing !== undefined) &&
            learningDisplayFieldOpRef.current.content_line_spacing ===
              spacingOpId &&
            nextDisplay.content_line_spacing !== confirmed.content_line_spacing
          ) {
            nextDisplay.content_line_spacing = confirmed.content_line_spacing;
            changed = true;
          }
          if (changed) {
            const normalized = normalizeLearningDisplay(nextDisplay);
            learningDisplayValueRef.current = normalized;
            setLearningDisplay(normalized);
            publishLearningDisplay(normalized, owner);
          }
        } catch (err) {
          const reverted = { ...learningDisplayValueRef.current };
          let changed = false;
          if (
            touchesScale &&
            learningDisplayFieldOpRef.current.content_font_scale === scaleOpId &&
            reverted.content_font_scale === optimistic.content_font_scale
          ) {
            reverted.content_font_scale =
              confirmedLearningDisplayRef.current.content_font_scale;
            changed = true;
          }
          if (
            touchesSpacing &&
            learningDisplayFieldOpRef.current.content_line_spacing ===
              spacingOpId &&
            reverted.content_line_spacing === optimistic.content_line_spacing
          ) {
            reverted.content_line_spacing =
              confirmedLearningDisplayRef.current.content_line_spacing;
            changed = true;
          }
          if (changed) {
            const normalized = normalizeLearningDisplay(reverted);
            learningDisplayValueRef.current = normalized;
            setLearningDisplay(normalized);
            publishLearningDisplay(normalized, owner);
          }
          throw err;
        }
      });
    },
    [],
  );

  const updateContentFontScale = useCallback(
    async (content_font_scale: LearningDisplay["content_font_scale"]) =>
      updateLearningDisplayPatch({ content_font_scale }),
    [updateLearningDisplayPatch],
  );
  const updateContentLineSpacing = useCallback(
    async (content_line_spacing: LearningDisplay["content_line_spacing"]) =>
      updateLearningDisplayPatch({ content_line_spacing }),
    [updateLearningDisplayPatch],
  );
  const resetLearningText = useCallback(
    async () => updateLearningDisplayPatch(DEFAULT_LEARNING_DISPLAY),
    [updateLearningDisplayPatch],
  );

  useEffect(() => {
    let request = 0;
    const onBoundary = () => {
      settingsGenerationRef.current += 1;
      const generation = ++request;
      const owner = recoveryPrincipal();
      displayOwnerRef.current = owner;
      learningDisplayFieldOpRef.current.content_font_scale =
        ++learningDisplayOpCounterRef.current;
      learningDisplayFieldOpRef.current.content_line_spacing =
        ++learningDisplayOpCounterRef.current;
      learningDisplayValueRef.current = DEFAULT_LEARNING_DISPLAY;
      confirmedLearningDisplayRef.current = DEFAULT_LEARNING_DISPLAY;
      setLearningDisplay(DEFAULT_LEARNING_DISPLAY);
      if (!owner) return;
      if (
        awaitingInitialPrincipalRef.current ||
        !initialSettingsSettledRef.current
      ) {
        awaitingInitialPrincipalRef.current = false;
        void loadSettingsRef.current();
        return;
      }
      void (async () => {
        try {
          const response = await apiFetch(apiUrl("/api/settings/display"), {
            skipAuthRedirect: true,
          });
          if (!response.ok) return;
          const display = normalizeLearningDisplay(await response.json());
          if (generation !== request || recoveryPrincipal() !== owner) return;
          learningDisplayValueRef.current = display;
          confirmedLearningDisplayRef.current = display;
          setLearningDisplay(display);
        } catch {
          /* An unavailable account starts at defaults. */
        }
      })();
    };
    window.addEventListener(RECOVERY_PRINCIPAL_CHANGED, onBoundary);
    if (!initialSettingsSettledRef.current) void loadSettingsRef.current();
    return () => {
      request += 1;
      settingsGenerationRef.current += 1;
      window.removeEventListener(RECOVERY_PRINCIPAL_CHANGED, onBoundary);
    };
  }, []);

  const embeddingDefaultDim = useCallback(
    (binding?: string) => {
      const match = (providers.embedding || []).find(
        (p) => p.value === (binding || "openai"),
      );
      return match?.default_dim || "3072";
    },
    [providers.embedding],
  );

  const saveRegistryWithStatus = useCallback(
    async (
      edit: RegistryEdit,
    ): Promise<{ ok: boolean; message: string | null }> => {
      const seq = ++registrySaveSeqRef.current;
      const isCurrent = captureSettingsOwnership();
      try {
        const response = await apiFetch(
          apiUrl("/api/settings/apply/registry"),
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(edit),
          },
        );
        const payload = await response.json();
        if (!response.ok)
          throw new Error(
            typeof payload.detail === "string"
              ? payload.detail
              : `HTTP ${response.status}`,
          );
        if (!isCurrent()) {
          return { ok: true, message: null };
        }
        const nextCatalog = payload.catalog as Catalog;
        if (seq > latestAppliedRegistrySeqRef.current) {
          latestAppliedRegistrySeqRef.current = seq;
          const prevCatalog = catalogRef.current;
          catalogRef.current = nextCatalog;
          setCatalog(nextCatalog);
          const normalized = reconcileRegistrySave(
            prevCatalog,
            prevCatalog,
            nextCatalog,
            edit,
          );
          setModelTests((current) => {
            const next = { ...current };
            for (const [key, result] of Object.entries(next)) {
              const [service, profileId, modelId] = JSON.parse(key) as [
                ServiceName,
                string,
                string | null,
              ];
              if (
                result.fingerprint ===
                modelTestFingerprint(prevCatalog, service, profileId, modelId)
              )
                next[key] = {
                  ...result,
                  fingerprint: modelTestFingerprint(
                    normalized,
                    service,
                    profileId,
                    modelId,
                  ),
                };
            }
            return next;
          });
        }
        invalidateLLMOptionsCache();
        return { ok: true, message: null };
      } catch (error) {
        const message = t("Could not apply: {{message}}", {
          message: error instanceof Error ? error.message : String(error),
        });
        return { ok: false, message };
      }
    },
    [captureSettingsOwnership, t],
  );

  const saveRegistry = useCallback(
    async (edit: RegistryEdit): Promise<boolean> =>
      (await saveRegistryWithStatus(edit)).ok,
    [saveRegistryWithStatus],
  );

  // ── Diagnostics ─────────────────────────────────────────────────────────
  // Reset capability snapshot when switching embedding profile/model so a
  // stale "Detected: Xd" hint doesn't bleed across profiles.
  useEffect(() => {
    setEmbeddingCapabilities(null);
  }, [
    catalog.services.embedding.active_profile_id,
    catalog.services.embedding.active_model_id,
  ]);

  const llmActiveProfileId = catalog.services.llm.active_profile_id;
  const llmActiveModelId = catalog.services.llm.active_model_id;
  useEffect(() => {
    setLlmContextDetection((current) => {
      if (!current) return null;
      if (
        current.profileId === llmActiveProfileId &&
        current.modelId === llmActiveModelId
      ) {
        return current;
      }
      return null;
    });
  }, [llmActiveProfileId, llmActiveModelId]);

  const runDetailedTest = useCallback(
    async (
      service: ServiceName,
      selection?: { profileId: string; modelId?: string },
    ) => {
      if (!catalogEditable || testBusyRef.current) return;
      const diagnosticCatalog = cloneCatalog(catalog);
      const target = diagnosticCatalog.services[service];
      const runProfileId = selection?.profileId ?? target.active_profile_id;
      const runModelId =
        service === "search"
          ? null
          : (selection?.modelId ?? target.active_model_id);
      const profile = target.profiles.find((item) => item.id === runProfileId);
      if (
        !profile ||
        (service !== "search" &&
          !profile.models.some(
            (item) => item.id === runModelId && item.model.trim(),
          ))
      )
        return;
      if (service === "task") target.mode = "profiles";
      target.active_profile_id = runProfileId;
      if (service !== "search") target.active_model_id = runModelId;
      const key = modelTestKey(service, profile.id, runModelId);
      const fingerprint = modelTestFingerprint(
        catalog,
        service,
        profile.id,
        runModelId,
      );
      let finished = false;
      testBusyRef.current = true;
      setTestRunning(service);
      setLogs("");
      setModelTests((current) => ({
        ...current,
        [key]: {
          state: "running",
          fingerprint,
          logs: "",
          message: t("Testing model…"),
        },
      }));
      const update = (patch: Partial<ModelTestState>) =>
        setModelTests((current) => ({
          ...current,
          [key]: { ...current[key], ...patch },
        }));
      const finish = (state: "success" | "failed", message: string) => {
        if (finished) return;
        finished = true;
        eventSourceRef.current?.close();
        eventSourceRef.current = null;
        testBusyRef.current = false;
        setTestRunning(null);
        update({ state, message });
        setDiagnosticsResults((current) => ({
          ...current,
          [service]: {
            state,
            message,
            profileId: profile.id,
            modelId: runModelId ?? null,
          },
        }));
      };
      try {
        const response = await apiFetch(
          apiUrl(`/api/settings/tests/${service}/start`),
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ catalog: diagnosticCatalog }),
          },
        );
        const payload = await response.json();
        if (!response.ok || !payload.run_id)
          throw new Error(
            typeof payload.detail === "string"
              ? payload.detail
              : t("Could not start diagnostics."),
          );
        const source = new EventSource(
          apiUrl(`/api/settings/tests/${service}/${payload.run_id}/events`),
          { withCredentials: true },
        );
        eventSourceRef.current = source;
        source.onmessage = (event) => {
          if (finished) return;
          try {
            const entry = JSON.parse(event.data);
            const line = `[${entry.type}] ${entry.message || ""}\n`;
            setLogs((current) => current + line);
            setModelTests((current) => ({
              ...current,
              [key]: {
                ...current[key],
                logs: current[key].logs + line,
                message: entry.message || current[key].message,
              },
            }));
            if (entry.type === "response" && entry.snippet)
              update({ response: entry.snippet });
            if (
              entry.type === "context_window" &&
              Number(entry.context_window) > 0
            ) {
              const context = {
                value: Number(entry.context_window),
                source: entry.source || "metadata",
                detail: entry.detail,
                detectedAt: entry.detected_at,
              };
              update({ context });
              if (service === "llm")
                setLlmContextDetection({
                  profileId: profile.id,
                  modelId: runModelId ?? null,
                  contextWindow: context.value,
                  source: context.source,
                  detail: context.detail,
                  detectedAt: context.detectedAt,
                });
            }
            if (entry.type === "capabilities") {
              update({
                dimension: entry.detected_dim,
                supportedDimensions: entry.supported_dimensions,
              });
              setEmbeddingCapabilities(entry);
            }
            // A probe never replaces the catalog or the user's in-progress edits.
            // Metadata is offered to the addressed model for explicit adoption.
            if (entry.type === "completed") finish("success", entry.message);
            if (entry.type === "failed") finish("failed", entry.message);
          } catch {
            finish("failed", t("Could not read the model test result."));
          }
        };
        source.onerror = () =>
          finish("failed", t("Diagnostics stream disconnected."));
      } catch (error) {
        finish(
          "failed",
          error instanceof Error
            ? error.message
            : t("Could not start diagnostics."),
        );
      }
    },
    [catalog, catalogEditable, t],
  );

  // ── Tour ────────────────────────────────────────────────────────────────
  // The tour drives a SpotlightOverlay rendered by the layout. When the step
  // changes, we navigate to the step's route; the overlay then resolves the
  // target via data-tour after the page renders.
  const startTour = useCallback(() => {
    if (TOUR_STEPS.length === 0) return;
    setTourStepIndex(0);
    // No router.push here — the route-sync effect below handles it,
    // and doing it in two places would issue a redundant push.
  }, []);

  // Pure state updaters — DO NOT call router.push inside these. React
  // may invoke the updater twice in StrictMode, and triggering a
  // separate component's setState (Router) from inside a setState
  // callback raises "Cannot update a component while rendering another".
  // The route is synced via the effect below.
  const advanceTour = useCallback(() => {
    setTourStepIndex((idx) => {
      const nextIdx = idx + 1;
      return nextIdx >= TOUR_STEPS.length ? -1 : nextIdx;
    });
  }, []);

  const goBackTour = useCallback(() => {
    setTourStepIndex((idx) => (idx > 0 ? idx - 1 : idx));
  }, []);

  const skipTour = useCallback(() => {
    setTourStepIndex(-1);
  }, []);

  // Sync the URL to the current tour step. Runs after render commits
  // so it never re-enters another component's render.
  useEffect(() => {
    if (tourStepIndex < 0 || tourStepIndex >= TOUR_STEPS.length) return;
    const step = TOUR_STEPS[tourStepIndex];
    router.push(step.route);
  }, [tourStepIndex, router]);

  // ── Derived ─────────────────────────────────────────────────────────────
  const settingsLoading = catalogEditable === null;

  const value = useMemo<SettingsContextValue>(
    () => ({
      catalog,
      status,
      providers,
      catalogEditable,
      settingsLoading,
      settingsError,
      reloadSettings: loadSettings,
      theme,
      language,
      responseLanguage,
      codeBlockTheme,
      codeBlockShowLineNumbers,
      codeBlockWrapLongLines,
      contentFontScale: learningDisplay.content_font_scale,
      contentLineSpacing: learningDisplay.content_line_spacing,
      updateContentFontScale,
      updateContentLineSpacing,
      resetLearningText,
      updateTheme,
      updateLanguage,
      updateResponseLanguage,
      updateCodeBlockTheme,
      updateCodeBlockShowLineNumbers,
      updateCodeBlockWrapLongLines,
      connectionTargets,
      taskKinds,
      llmContextDetection,
      saveRegistry,
      saveRegistryWithStatus,
      getLatestCatalog,
      logs,
      testRunning,
      modelTests,
      diagnosticsResults,
      embeddingCapabilities,
      runDetailedTest,
      embeddingDefaultDim,
      tourStepIndex,
      startTour,
      advanceTour,
      goBackTour,
      skipTour,
      activeSection,
      setActiveSection,
    }),
    [
      activeSection,
      catalog,
      catalogEditable,
      codeBlockShowLineNumbers,
      codeBlockTheme,
      codeBlockWrapLongLines,
      connectionTargets,
      diagnosticsResults,
      embeddingCapabilities,
      embeddingDefaultDim,
      language,
      learningDisplay.content_font_scale,
      learningDisplay.content_line_spacing,
      llmContextDetection,
      loadSettings,
      logs,
      modelTests,
      providers,
      resetLearningText,
      responseLanguage,
      runDetailedTest,
      saveRegistry,
      saveRegistryWithStatus,
      getLatestCatalog,
      setActiveSection,
      settingsError,
      settingsLoading,
      skipTour,
      startTour,
      advanceTour,
      goBackTour,
      status,
      taskKinds,
      testRunning,
      theme,
      tourStepIndex,
      updateCodeBlockShowLineNumbers,
      updateCodeBlockTheme,
      updateCodeBlockWrapLongLines,
      updateContentFontScale,
      updateContentLineSpacing,
      updateLanguage,
      updateResponseLanguage,
      updateTheme,
    ],
  );

  return (
    <SettingsContext.Provider value={value}>
      {children}
    </SettingsContext.Provider>
  );
}
