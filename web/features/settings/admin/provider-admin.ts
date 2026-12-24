// MIT-licensed project file (not derived from DeepTutor sources).

import type {
  ApiFormat,
  ConnectionTarget,
  ProviderOption,
  ProviderServiceOverrides,
  ServiceName,
} from "@/lib/model-catalog-types";
import {
  PROVIDER_SERVICES,
  REGISTRY_SERVICES,
  providerServiceSupport,
  type ProviderSource,
  type RegistryEdit,
} from "@/lib/provider-registry";

/**
 * The admin provider board keeps three filter chips, because those are the
 * three shape of thing a provider is chosen for in this app. Search and
 * generation providers are still configurable; they simply are not a filter.
 */
export const PROVIDER_FILTERS = [
  { id: "llm", label: "Language" },
  { id: "embedding", label: "Embedding" },
  { id: "voice", label: "Voice" },
] as const;

export type ProviderFilter = (typeof PROVIDER_FILTERS)[number]["id"];

/** Pinned to the head of the add dialog, in this order. */
const COMMON_PROVIDER_ORDER = [
  "deepseek",
  "dashscope",
  "aliyun",
  "openrouter",
  "custom",
] as const;

export type ProviderChoice = {
  value: string;
  label: string;
  services: ServiceName[];
  base_url?: string;
  base_urls?: Record<string, string>;
  default_model?: string;
  api_formats?: string[];
  default_api_format?: string;
  auth_mode?: "api_key" | "oauth";
};

function isCommon(value: string) {
  return (COMMON_PROVIDER_ORDER as readonly string[]).includes(value);
}

function commonRank(value: string) {
  const index = (COMMON_PROVIDER_ORDER as readonly string[]).indexOf(value);
  return index === -1 ? COMMON_PROVIDER_ORDER.length : index;
}

/** Common choices first in a fixed order, then the rest alphabetically. */
export function orderProviderChoices<T extends { value: string; label: string }>(
  choices: T[],
): T[] {
  return [...choices].sort((a, b) => {
    const aCommon = isCommon(a.value);
    const bCommon = isCommon(b.value);
    if (aCommon !== bCommon) return aCommon ? -1 : 1;
    if (aCommon && bCommon) return commonRank(a.value) - commonRank(b.value);
    return a.label.localeCompare(b.label);
  });
}

export function providerMatchesFilter(
  choice: Pick<ProviderChoice, "services">,
  filter: ProviderFilter | null,
): boolean {
  if (!filter) return true;
  if (filter === "voice")
    return (
      choice.services.includes("tts") || choice.services.includes("stt")
    );
  return choice.services.includes(filter);
}

/**
 * The tags a new connection starts on before the user changes anything.
 *
 * A custom endpoint follows the same rule as a saved one: the generic
 * OpenAI-compatible binding is known for language models, while every other
 * service stays off until the user turns it on. Vendor entries use the
 * services their adapter table declares.
 */
export function providerChoiceAutoServices(
  choice: Pick<ProviderChoice, "value" | "services"> | undefined,
): ServiceName[] {
  if (!choice) return [];
  if (choice.value === "custom")
    return choice.services.includes("llm") ? ["llm"] : [];
  return choice.services;
}

/** Connection addresses are HTTP(S) URLs; a bare hostname is not enough. */
export function validProviderAddress(value: string): boolean {
  try {
    const parsed = new URL(value);
    return (
      ["http:", "https:"].includes(parsed.protocol) &&
      !parsed.username &&
      !parsed.password &&
      Boolean(parsed.hostname)
    );
  } catch {
    return false;
  }
}

/**
 * Every vendor a new connection can be created for, with the services the
 * backend's provider tables vouch for. Legacy protocol aliases are folded into
 * their vendor already, so they never appear as separate choices.
 */
export function providerChoices(
  providers: Record<ServiceName, ProviderOption[]>,
  connectionTargets: ConnectionTarget[],
): ProviderChoice[] {
  const options = [
    ...new Map(
      REGISTRY_SERVICES.flatMap((service) =>
        (providers[service] ?? [])
          .filter(
            (option) =>
              option.value !== "none" && option.status !== "deprecated",
          )
          .map((option) => [option.value, { ...option, service }] as const),
      ).reverse(),
    ).values(),
  ]
    .filter((option) => option.status !== "legacy")
    .map<ProviderChoice>((option) => ({
      value: option.value,
      label: option.label,
      base_url: option.base_url,
      base_urls: option.base_urls,
      default_model: option.default_model,
      api_formats: option.api_formats,
      default_api_format: option.default_api_format,
      auth_mode: option.auth_mode,
      services: PROVIDER_SERVICES.filter(
        (service) =>
          providers[service]?.some(
            (provider) =>
              provider.value === option.value &&
              provider.status !== "deprecated",
          ) ||
          Boolean(
            connectionTargets.find(
              (target) => target.provider === option.value,
            )?.services[service],
          ),
      ),
    }));
  return orderProviderChoices(options);
}

/** A stored key is never rendered; this is the only thing the row asks about it. */
export function providerHasStoredKey(source: ProviderSource): boolean {
  const key = source.source.api_key;
  if (Array.isArray(key)) return key.some((item) => String(item).trim());
  return Boolean(String(key ?? "").trim());
}

/** Saved custom connections keep the name their models point at. */
export function providerNameLocked(source: ProviderSource): boolean {
  return source.provider === "custom";
}

export function providerDefaultUrl(
  source: ProviderSource,
  choice: ProviderChoice | undefined,
): string {
  if (!choice) return "";
  const format =
    (source.source as { api_format?: ApiFormat }).api_format ??
    (choice.default_api_format as ApiFormat | undefined) ??
    "auto";
  return choice.base_urls?.[format] || choice.base_url || "";
}

export type ProviderEditDraft = {
  name: string;
  baseUrl: string;
  apiKey: string;
  /** True only once a replacement key has actually been typed. */
  apiKeyTouched: boolean;
  /** True while the replacement field is on screen, typed into or not. */
  apiKeyEditing: boolean;
  apiFormat: ApiFormat;
  serviceOverrides: ProviderServiceOverrides;
};

export function providerDraft(source: ProviderSource): ProviderEditDraft {
  const target = source.source as {
    api_format?: ApiFormat;
    wire_api?: string;
  };
  return {
    name: source.name,
    baseUrl: source.source.base_url ?? "",
    apiKey: "",
    apiKeyTouched: false,
    apiKeyEditing: false,
    apiFormat:
      target.api_format ??
      (target.wire_api === "responses" ? "openai_responses" : "auto"),
    serviceOverrides: structuredClone(source.source.service_overrides ?? {}),
  };
}

export function providerDraftChanged(
  initial: ProviderEditDraft,
  draft: ProviderEditDraft,
  nameLocked: boolean,
): boolean {
  return (
    (!nameLocked && initial.name !== draft.name) ||
    initial.baseUrl !== draft.baseUrl ||
    initial.apiFormat !== draft.apiFormat ||
    draft.apiKeyTouched ||
    JSON.stringify(initial.serviceOverrides) !==
      JSON.stringify(draft.serviceOverrides)
  );
}

export function providerSaveEdit(
  source: ProviderSource,
  initial: ProviderEditDraft,
  draft: ProviderEditDraft,
  nameLocked: boolean,
): RegistryEdit {
  const fields: Record<string, unknown> = {};
  if (!nameLocked && initial.name !== draft.name)
    fields.name = draft.name.trim() || initial.name;
  if (initial.baseUrl !== draft.baseUrl)
    fields.base_url = draft.baseUrl.trim();
  if (initial.apiFormat !== draft.apiFormat)
    fields.api_format = draft.apiFormat;
  if (draft.apiKeyTouched) fields.api_key = draft.apiKey;
  if (
    JSON.stringify(initial.serviceOverrides) !==
    JSON.stringify(draft.serviceOverrides)
  )
    fields.service_overrides = draft.serviceOverrides;
  // A changed address, credential or protocol invalidates what the last probe
  // saw. Clearing the discovery here keeps the next open from vouching for a
  // connection the user has since edited.
  if (
    "base_url" in fields ||
    "api_key" in fields ||
    "api_format" in fields
  )
    fields.discovery = null;
  return { kind: "provider", ref: source.ref, fields };
}

export function providerDeleteEdit(source: ProviderSource): RegistryEdit {
  return { kind: "provider", ref: source.ref, delete: true };
}

/**
 * The services a saved provider supplies before any manual override. The
 * support lookup normally reads the saved patch first, so this asks it against
 * a copy without one; "restore auto" must go back to the adapter table rather
 * than to the last manual answer.
 */
export function providerAutoServices(
  source: ProviderSource,
  connectionTargets: ConnectionTarget[],
  providers: Record<ServiceName, ProviderOption[]>,
): ServiceName[] {
  const automatic = {
    ...source,
    source: { ...source.source, service_overrides: undefined },
  };
  return PROVIDER_SERVICES.filter(
    (service) =>
      providerServiceSupport(
        automatic,
        service,
        connectionTargets,
        providers,
      ).enabled,
  );
}

export type NewProviderInput = {
  id: string;
  name: string;
  provider: string;
  baseUrl: string;
  apiKey: string;
  apiFormat: ApiFormat;
  sourceService?: ServiceName;
  serviceOverrides?: ProviderServiceOverrides;
};

/** The registry edit that creates a connection and its credential in one save. */
export function newProviderEdit(input: NewProviderInput): RegistryEdit {
  const overrides = input.serviceOverrides;
  return {
    kind: "provider",
    ref: { connection_id: input.id },
    fields: {
      name: input.name.trim(),
      provider: input.provider,
      base_url: input.baseUrl.trim(),
      api_key: input.apiKey,
      api_format: input.apiFormat,
      ...(input.sourceService ? { source_service: input.sourceService } : {}),
      ...(overrides && Object.keys(overrides).length
        ? { service_overrides: overrides }
        : {}),
    },
  };
}
