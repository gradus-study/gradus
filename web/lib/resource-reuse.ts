// Modified by the Gradus project, 2026.
export const RESOURCE_KINDS = [
  "attachments",
  "chat_history",
  "my_agents",
  "question_bank",
  "knowledge",
  "persona",
  "agent",
  "skills",
  "mcp",
] as const;
export type ResourceKind = (typeof RESOURCE_KINDS)[number];
export type ResourceReuse = Record<ResourceKind, boolean>;
export const DEFAULT_RESOURCE_REUSE: ResourceReuse = {
  attachments: false,
  chat_history: false,
  my_agents: false,
  question_bank: false,
  knowledge: true,
  persona: true,
  agent: true,
  skills: true,
  mcp: true,
};
export function retainedKnowledgeBases(
  names: string[],
  agents: Set<string>,
  reuse: ResourceReuse,
) {
  return names.filter(
    (name) => reuse[agents.has(name) ? "agent" : "knowledge"],
  );
}
