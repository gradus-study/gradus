// MIT-licensed project file (not derived from DeepTutor sources).

import type { Catalog, ServiceName } from "@/lib/model-catalog-types";
import { flattenModels, type ProviderSource } from "@/lib/provider-registry";

/**
 * The model page's three tabs. Search and generation keep their own admin
 * pages; a model table is for the things you pick for a turn.
 */
export const MODEL_TABS = [
  { id: "llm", label: "Language", services: ["llm", "task"] as ServiceName[] },
  {
    id: "embedding",
    label: "Embedding",
    services: ["embedding"] as ServiceName[],
  },
  { id: "voice", label: "Voice", services: ["tts", "stt"] as ServiceName[] },
] as const;

export type ModelTab = (typeof MODEL_TABS)[number]["id"];

function modelTabServices(tab: ModelTab): ServiceName[] {
  return [...(MODEL_TABS.find((item) => item.id === tab)?.services ?? [])];
}

export type ModelRow = ReturnType<typeof flattenModels>[number];

export function modelRows(catalog: Catalog, tab: ModelTab): ModelRow[] {
  return flattenModels(catalog, modelTabServices(tab)).filter(
    (row) => row.model,
  );
}

export function modelLabel(row: ModelRow): string {
  return (
    row.model?.name ||
    row.model?.model ||
    row.profile.display_name ||
    row.profile.name
  );
}

export function modelIsDefault(catalog: Catalog, row: ModelRow): boolean {
  const bucket = catalog.services[row.service];
  return (
    bucket.active_profile_id === row.profile.id &&
    (!row.model || bucket.active_model_id === row.model.id) &&
    (row.service !== "task" ||
      (bucket.mode !== "inherit" && bucket.mode !== "reference"))
  );
}

/** A model that a background task points at cannot be deleted from under it. */
export function modelAssignedToTask(catalog: Catalog, row: ModelRow): boolean {
  if (!row.model) return false;
  const task = catalog.services.task;
  return [task, ...Object.values(task.overrides ?? {})].some(
    (choice) =>
      (row.service === "llm" &&
        choice.mode === "reference" &&
        choice.selection?.profile_id === row.profile.id &&
        choice.selection?.model_id === row.model?.id) ||
      (row.service === "task" &&
        choice.mode === "profiles" &&
        choice.active_profile_id === row.profile.id &&
        choice.active_model_id === row.model?.id),
  );
}

export function modelManaged(row: ModelRow): boolean {
  return Boolean(
    row.model?.managed_by || row.profile.read_only || row.profile.managed_by,
  );
}

/** A provider's model list as the add dialog offers it: deduplicated, typed first. */
export function providerModelSuggestions(
  source: ProviderSource | undefined,
  preferred: string,
): string[] {
  return [
    ...new Set(
      [
        preferred,
        ...(source?.source.discovery?.models ?? []).map((item) => item.id),
      ].filter(Boolean),
    ),
  ];
}
