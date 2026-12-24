// MIT-licensed project file (not derived from DeepTutor sources).

import type { GrantPayload, MultiUserResources } from "./types";

/**
 * The five access sections the user detail page edits one at a time.
 * Each dialog owns exactly one of these; saving loads
 * the freshest grant and replaces only this section, so every other field —
 * while preserving every unrelated grant field.
 */
export interface AccessSectionValues {
  models: GrantPayload["models"];
  skills: GrantPayload["skills"];
  /** null = default (all system tools); array = whitelist. */
  tools: string[] | null;
  /** null = default (no MCP tools); array = whitelist. */
  mcp: string[] | null;
}

export type AccessKind = keyof AccessSectionValues;

export const ACCESS_KINDS: AccessKind[] = [
  "models",
  "skills",
  "tools",
  "mcp",
];

export function readSection(
  grant: GrantPayload,
  kind: AccessKind,
): AccessSectionValues[AccessKind] {
  switch (kind) {
    case "models":
      return grant.models;
    case "skills":
      return grant.skills;
    case "tools":
      return grant.enabled_tools;
    case "mcp":
      return grant.mcp_tools;
  }
}

/** Return a copy of `grant` with only `kind` replaced by `value`. */
export function applySection(
  grant: GrantPayload,
  kind: AccessKind,
  value: AccessSectionValues[AccessKind],
): GrantPayload {
  const next = structuredClone(grant);
  switch (kind) {
    case "models":
      next.models = value as GrantPayload["models"];
      break;
    case "skills":
      next.skills = value as GrantPayload["skills"];
      break;
    case "tools":
      next.enabled_tools = value as string[] | null;
      break;
    case "mcp":
      next.mcp_tools = value as string[] | null;
      break;
  }
  return next;
}

/** A model is identified by its profile plus model id. */
export function modelKey(profileId: string, modelId: string): string {
  return `${profileId}:${modelId}`;
}

export function selectedModelKeys(models: GrantPayload["models"]): Set<string> {
  const keys = new Set<string>();
  for (const item of models.llm) {
    const profileId = String(item.profile_id ?? "");
    const ids = Array.isArray(item.model_ids) ? item.model_ids : [];
    if (ids.length === 0) keys.add(modelKey(profileId, ""));
    for (const id of ids) keys.add(modelKey(profileId, String(id)));
  }
  return keys;
}

export function countSelectedModels(grant: GrantPayload): number {
  return grant.models.llm.reduce((total, item) => {
    if (Array.isArray(item.model_ids)) return total + item.model_ids.length;
    return total + 1;
  }, 0);
}

export function totalResourceModels(resources: MultiUserResources): number {
  return resources.models.llm.reduce(
    (total, profile) => total + (profile.models?.length ?? 0),
    0,
  );
}

/** Toggle one model within its profile, dropping profiles left empty. */
export function toggleModel(
  models: GrantPayload["models"],
  profileId: string,
  modelId: string,
): GrantPayload["models"] {
  const next = structuredClone(models);
  const items = next.llm;
  const existing = items.find((item) => item.profile_id === profileId);
  if (!existing) {
    items.push({ profile_id: profileId, model_ids: [modelId], source: "admin" });
    return next;
  }
  const ids = new Set(
    Array.isArray(existing.model_ids) ? existing.model_ids : [],
  );
  if (ids.has(modelId)) ids.delete(modelId);
  else ids.add(modelId);
  existing.model_ids = Array.from(ids);
  next.llm = items.filter((item) =>
    Array.isArray(item.model_ids) ? item.model_ids.length > 0 : true,
  );
  return next;
}

export function selectedIds(
  items: Array<Record<string, unknown>>,
  field: string,
): Set<string> {
  return new Set(
    items.map((item) => String(item[field] ?? item.id ?? "")),
  );
}

/** Toggle a skill by name (stored as skill_id). */
export function toggleSkill(
  skills: GrantPayload["skills"],
  name: string,
): GrantPayload["skills"] {
  const exists = selectedIds(skills, "skill_id").has(name);
  return exists
    ? skills.filter(
        (item) => String(item.skill_id ?? item.id ?? "") !== name,
      )
    : [...skills, { skill_id: name, access: "use", source: "admin" }];
}

export function toggleName(list: string[], name: string): string[] {
  return list.includes(name)
    ? list.filter((item) => item !== name)
    : [...list, name];
}
