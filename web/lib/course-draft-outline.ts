// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Draft outline helpers, shared by the conversation card and the draft page.
 *
 * A learner's direct edit keeps every id and relation it can: the server keeps the ids
 * of nodes it is given, so dropping one here would delete evidence that belongs to that node.
 */
import type { MapModule, ModuleInit } from "./learning-api";

/** The outline as `PUT /map` takes it, keeping every id and relation it can. */
export function outlineToMap(modules: MapModule[]): ModuleInit[] {
  const kept = new Set(modules.flatMap((module) => module.knowledge_points.map((kp) => kp.id)));
  return modules.map((module, index) => ({
    id: module.id,
    name: module.name,
    objective: module.objective || "",
    order: index,
    knowledge_points: module.knowledge_points.map((kp) => ({
      id: kp.id,
      name: kp.name,
      type: kp.type,
      // Keep the sentence when a payload has it; the field is optional.
      ...(kp.can_do ? { can_do: kp.can_do } : {}),
      module_id: module.id,
      prerequisite_ids: kp.prerequisite_ids.filter((id) => kept.has(id)),
      topic_source_ids: kp.topic_source_ids,
    })),
  }));
}

export function moveItem<T>(items: T[], from: number, to: number): T[] {
  if (from === to || from < 0 || to < 0 || from >= items.length || to >= items.length) {
    return items;
  }
  const next = [...items];
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved);
  return next;
}

/** A new section: one knowledge point of the same name until the tutor refines it. */
export function newSection(name: string): MapModule {
  return {
    id: "",
    name,
    objective: "",
    order: 0,
    mastered: 0,
    total: 1,
    knowledge_points: [
      {
        id: "",
        name,
        type: "concept",
        prerequisite_ids: [],
        topic_source_ids: [],
        status: "new",
        mastery: 0,
        mastery_source: "",
        override_note: "",
      },
    ],
  };
}
