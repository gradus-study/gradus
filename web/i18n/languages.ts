// Modified by the Gradus project, 2026.
/** UI locales that have a selectable bundle. The bundles may fall back to English per key. */
export const APP_LANGUAGES = [
  { code: "en", labelKey: "language.english" },
  { code: "zh", labelKey: "language.chinese" },
  { code: "ja", labelKey: "language.japanese" },
] as const;

export type AppLanguage = (typeof APP_LANGUAGES)[number]["code"];

const SUPPORTED_CODES: ReadonlySet<string> = new Set(
  APP_LANGUAGES.map(({ code }) => code),
);

export function isAppLanguage(value: unknown): value is AppLanguage {
  return typeof value === "string" && SUPPORTED_CODES.has(value);
}

export function normalizeLanguage(value: unknown): AppLanguage {
  if (typeof value !== "string") return "en";
  const code = value.trim().toLowerCase().replaceAll("_", "-");
  const base = code.split("-", 1)[0];
  if (base === "zh" || base === "cn" || code === "chinese") return "zh";
  if (base === "ja" || base === "jp" || code === "japanese") return "ja";
  return "en";
}

/** Model output can use more languages than the app UI locale supports. */
export type ResponseLanguage =
  | "en"
  | "zh"
  | "zh-tw"
  | "ja"
  | "ko"
  | "es"
  | "fr"
  | "de"
  | "ru"
  | "pt"
  | "it"
  | "ar"
  | "pl"
  | "uk"
  | "ms"
  | "vi"
  | "tr";

export interface LanguagePreference {
  language: AppLanguage;
  responseLanguage: ResponseLanguage;
}

/** The shipped language matching one BCP-47 tag, or `null` if unsupported.
 *
 * `zh-*` collapses to `zh`; every other tag matches by its primary language
 * subtag against the same `APP_LANGUAGES` table the picker renders.
 */
export function supportedLanguageForLocale(
  locale: string | null | undefined,
): AppLanguage | null {
  if (typeof locale !== "string" || !locale.trim()) return null;
  const base = locale.trim().toLowerCase().replaceAll("_", "-").split("-")[0];
  const code = base === "cn" ? "zh" : base;
  return SUPPORTED_CODES.has(code) ? (code as AppLanguage) : null;
}

/** Map one browser/system locale to the UI + model-output language pair. */
export function preferredLanguagesForLocale(
  locale: string | null | undefined,
): LanguagePreference | null {
  const language = supportedLanguageForLocale(locale);
  return language ? { language, responseLanguage: language } : null;
}

/** Resolve `navigator.languages` in preference order, defaulting to English. */
export function preferredLanguagesFromLocales(
  locales: readonly string[] | null | undefined,
): LanguagePreference {
  for (const locale of locales ?? []) {
    const preferred = preferredLanguagesForLocale(locale);
    if (preferred) return preferred;
  }
  return {
    // No shipped locale at all (older engine, empty list, SSR, or a browser
    // set to an unsupported language): keep the product default.
    language: "en",
    responseLanguage: "en",
  };
}
