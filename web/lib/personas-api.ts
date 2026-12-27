// Modified by the Gradus project, 2026.

import { apiFetch, apiUrl } from "@/core/http/client";
import { invalidateClientCache, withClientCache } from "@/core/client-cache";
import { asJsonOrThrow as asJson } from "@/core/http/client";

const PERSONAS_CACHE_PREFIX = "personas:";
const PERSONA_DEFAULT_CACHE_KEY = "personas:default";

export type PersonaSource = "user" | "admin";

export interface PersonaInfo {
  /** Server-generated id. Never rendered in the UI. */
  name: string;
  /** What the user typed; equals `name` for personas saved before it existed. */
  display_name: string;
  description: string;
  source: PersonaSource;
  read_only: boolean;
}

export interface PersonaDetail extends PersonaInfo {
  content: string;
}

export interface CreatePersonaPayload {
  /** Free-text name; the server derives the id. */
  name: string;
  description: string;
  content: string;
}

export interface UpdatePersonaPayload {
  description?: string;
  content?: string;
  display_name?: string;
}

function normalizeSource(raw: unknown): PersonaSource {
  return raw === "admin" ? "admin" : "user";
}

function normalizeInfo(item: {
  name?: unknown;
  display_name?: unknown;
  description?: unknown;
  source?: unknown;
  read_only?: unknown;
}): PersonaInfo {
  const name = String(item?.name ?? "");
  return {
    name,
    display_name: String(item?.display_name ?? "") || name,
    description: String(item?.description ?? ""),
    source: normalizeSource(item?.source),
    read_only: Boolean(item?.read_only),
  };
}

export async function listPersonas(options?: {
  force?: boolean;
}): Promise<PersonaInfo[]> {
  return withClientCache<PersonaInfo[]>(
    `${PERSONAS_CACHE_PREFIX}list`,
    async () => {
      const response = await apiFetch(apiUrl("/api/personas"), {
        cache: "no-store",
      });
      const data = await asJson(response);
      const items = Array.isArray(data?.personas) ? data.personas : [];
      return items.map(normalizeInfo);
    },
    { force: options?.force },
  );
}

export async function getPersona(name: string): Promise<PersonaDetail> {
  const response = await apiFetch(
    apiUrl(`/api/personas/${encodeURIComponent(name)}`),
    {
      cache: "no-store",
    },
  );
  const data = await asJson(response);
  return {
    ...normalizeInfo({ ...data, name: data?.name ?? name }),
    content: String(data?.content ?? ""),
  };
}

export async function createPersona(
  payload: CreatePersonaPayload,
): Promise<PersonaInfo> {
  const response = await apiFetch(apiUrl("/api/personas"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: payload.name,
      // The typed name is the display name; `name` additionally pins the id
      // when what was typed already is a valid slug (a clash is then a 409).
      display_name: payload.name,
      description: payload.description,
      content: payload.content,
    }),
  });
  const data = await asJson(response);
  invalidatePersonasCache();
  return normalizeInfo({ ...data, name: data?.name ?? payload.name });
}

export async function updatePersona(
  name: string,
  payload: UpdatePersonaPayload,
): Promise<PersonaInfo> {
  const response = await apiFetch(
    apiUrl(`/api/personas/${encodeURIComponent(name)}`),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  const data = await asJson(response);
  invalidatePersonasCache();
  return normalizeInfo({ ...data, name: data?.name ?? name });
}

export async function deletePersona(name: string): Promise<void> {
  const response = await apiFetch(
    apiUrl(`/api/personas/${encodeURIComponent(name)}`),
    {
      method: "DELETE",
    },
  );
  await asJson(response);
  invalidatePersonasCache();
}

export function invalidatePersonasCache() {
  invalidateClientCache(PERSONAS_CACHE_PREFIX);
}

/** The persona a turn falls back to when the conversation names none. */
export async function getDefaultPersona(options?: {
  force?: boolean;
}): Promise<string> {
  return withClientCache<string>(
    PERSONA_DEFAULT_CACHE_KEY,
    async () => {
      const response = await apiFetch(apiUrl("/api/settings/persona-default"), {
        cache: "no-store",
      });
      const data = await asJson(response);
      return String(data?.settings?.default_persona ?? "");
    },
    { force: options?.force },
  );
}

export async function setDefaultPersona(name: string): Promise<string> {
  const response = await apiFetch(apiUrl("/api/settings/persona-default"), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ default_persona: name }),
  });
  const data = await asJson(response);
  invalidateClientCache(PERSONA_DEFAULT_CACHE_KEY);
  return String(data?.settings?.default_persona ?? "");
}
