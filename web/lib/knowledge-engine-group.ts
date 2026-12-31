// Modified by the Gradus project, 2026.
export type KnowledgeEngineGroup = "local" | "server" | "cloud";

const LOCAL_ENGINE_IDS = new Set(["library_search"]);

/**
 * Keep the Knowledge Center grouping stable for the built-in engines while
 * still giving future providers a sensible home.
 */
export function knowledgeEngineGroup(provider: {
  id: string;
  requires_api_key?: boolean;
}): KnowledgeEngineGroup {
  if (LOCAL_ENGINE_IDS.has(provider.id)) return "local";
  return provider.requires_api_key ? "cloud" : "local";
}
