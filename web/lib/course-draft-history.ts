// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * What changed between two versions of a course draft.
 *
 * The server appends a version (AI build, learner save, restore) with the whole draft in it. The
 * page never invents a stored diff: it pairs sections across two snapshots here, so the same
 * snapshot always produces the same marks. Identity is the section id first, then the name, then
 * the name alone: a learner's own save and an AI revision that keeps a section both keep its id,
 * while a section with neither the old id nor the old name is a genuine add (and the old one a
 * genuine removal). Position is deliberately not used — adding one section while removing another
 * must not read as a rename.
 */
import type { CourseDraft, CourseDraftSnapshotModule, CourseDraftVersion } from "./course-api";
import type { MapModule } from "./learning-api";
import type { CourseDraftSnapshot } from "./course-api";

export type DraftMark = "add" | "chg" | "over";

export interface DraftSectionChange {
  /** The section id the panel edits (a fresh one when the AI rebuilt it). */
  id: string;
  kind: DraftMark;
  name: string;
  previousName: string;
}

export interface DraftRemovedSection {
  id: string;
  name: string;
}

/** One knowledge point the AI version added, changed, or wrote over the learner's section. */
export interface DraftKnowledgePointChange {
  id: string;
  /** The section the point belongs to (the panel groups the marks by it). */
  sectionId: string;
  kind: DraftMark;
  name: string;
  /** The point's earlier name, empty for an added point. */
  previousName: string;
}

/** A section the learner wrote and the AI later changed, with the text to put back. */
export interface DraftOverride {
  id: string;
  learnerName: string;
}

type Section = Pick<CourseDraftSnapshotModule, "id" | "name">;

/** A version's snapshot: inline when a caller supplied one (tests), else the lazily fetched map. */
function snapshotOf(
  draft: CourseDraft | null | undefined,
  version: number,
  snapshots?: Map<number, CourseDraftSnapshot>,
): CourseDraftSnapshot | undefined {
  const inline = CourseDraftHistory.versions(draft).find((item) => item.version === version)
    ?.snapshot;
  return inline ?? snapshots?.get(version);
}

function pairs<T extends Section>(previous: readonly T[], current: readonly T[]) {
  const byId = new Map(previous.map((item) => [item.id, item]));
  const byName = new Map(previous.map((item) => [item.name, item]));
  const used = new Set<string>();
  const matched = new Map<string, T>();
  for (const item of current) {
    const hit = byId.get(item.id) ?? byName.get(item.name);
    if (hit && !used.has(hit.id)) {
      matched.set(item.id, hit);
      used.add(hit.id);
    }
  }
  return { matched, remaining: previous.filter((item) => !used.has(item.id)) };
}

export class CourseDraftHistory {
  static versions(draft: CourseDraft | null | undefined): CourseDraftVersion[] {
    return Array.isArray(draft?.versions) ? draft!.versions! : [];
  }

  static current(draft: CourseDraft | null | undefined): CourseDraftVersion | null {
    const versions = CourseDraftHistory.versions(draft);
    return versions.length ? versions[versions.length - 1] : null;
  }

  static previous(draft: CourseDraft | null | undefined): CourseDraftVersion | null {
    const versions = CourseDraftHistory.versions(draft);
    return versions.length > 1 ? versions[versions.length - 2] : null;
  }

  /** The number the card and the page show; 0 before a history exists. */
  static version(draft: CourseDraft | null | undefined): number {
    return CourseDraftHistory.current(draft)?.version ?? draft?.version ?? 0;
  }

  /** "vN · 已修改": the current version is the learner's own save. */
  static userModified(draft: CourseDraft | null | undefined): boolean {
    return CourseDraftHistory.current(draft)?.author === "user";
  }

  /**
   * The learner's latest saved text for each section, when an AI version came after it. Used for
   * "覆盖了你的修改" and its undo.
   */
  static overrides(
    draft: CourseDraft | null | undefined,
    snapshots?: Map<number, CourseDraftSnapshot>,
  ): Map<string, DraftOverride> {
    const out = new Map<string, DraftOverride>();
    const current = CourseDraftHistory.current(draft);
    if (!current || current.author !== "ai") return out;
    const versions = CourseDraftHistory.versions(draft);
    const learner = [...versions].reverse().find((item) => item.author === "user");
    if (!learner) return out;
    const learnerSections = snapshotOf(draft, learner.version, snapshots)?.outline ?? [];
    const currentSections = snapshotOf(draft, current.version, snapshots)?.outline ?? [];
    if (!learnerSections.length || !currentSections.length) return out;
    // A revision may mint fresh ids for a renamed section (the builder matches by name), so the
    // id/name pass is followed by a same-position pass among the leftovers. An insertion at the
    // top or a removal plus a different insertion elsewhere leaves no same-position pair, which
    // keeps those genuine add/remove changes out of the override marks.
    const { matched } = pairs(learnerSections, currentSections);
    const used = new Set([...matched.values()].map((item) => item.id));
    for (const [index, section] of currentSections.entries()) {
      let written = matched.get(section.id);
      if (!written) {
        const byPosition = learnerSections[index];
        if (byPosition && !used.has(byPosition.id)) {
          written = byPosition;
          used.add(byPosition.id);
        }
      }
      if (written && written.name !== section.name) {
        out.set(section.id, { id: section.id, learnerName: written.name });
      }
    }
    return out;
  }

  /** Section-level changes of the current version against the one before it; none for a save. */
  static changes(
    draft: CourseDraft | null | undefined,
    snapshots?: Map<number, CourseDraftSnapshot>,
  ): DraftSectionChange[] {
    const current = CourseDraftHistory.current(draft);
    const previous = CourseDraftHistory.previous(draft);
    if (!current || !previous || current.author !== "ai") return [];
    const currentSections = snapshotOf(draft, current.version, snapshots)?.outline;
    const previousSections = snapshotOf(draft, previous.version, snapshots)?.outline;
    if (!currentSections || !previousSections) return [];
    const overrides = CourseDraftHistory.overrides(draft, snapshots);
    const { matched } = pairs(previousSections, currentSections);
    const changes: DraftSectionChange[] = [];
    for (const section of currentSections) {
      const before = matched.get(section.id);
      const override = overrides.get(section.id);
      if (!before) {
        // A rename that minted a fresh id reads as new to the id/name pass; the learner-text pass
        // still knows it was their section, so it carries 「覆盖了你的修改」 instead of 「新增」.
        changes.push({
          id: section.id,
          kind: override ? "over" : "add",
          name: section.name,
          previousName: override?.learnerName ?? "",
        });
      } else if (before.name !== section.name) {
        changes.push({
          id: section.id,
          kind: override ? "over" : "chg",
          name: section.name,
          previousName: before.name,
        });
      }
    }
    return changes;
  }

  static removed(
    draft: CourseDraft | null | undefined,
    snapshots?: Map<number, CourseDraftSnapshot>,
  ): DraftRemovedSection[] {
    const current = CourseDraftHistory.current(draft);
    const previous = CourseDraftHistory.previous(draft);
    if (!current || !previous || current.author !== "ai") return [];
    const currentSections = snapshotOf(draft, current.version, snapshots)?.outline;
    const previousSections = snapshotOf(draft, previous.version, snapshots)?.outline;
    if (!currentSections || !previousSections) return [];
    const { remaining } = pairs(previousSections, currentSections);
    // The learner's text for a section the AI replaced (fresh id) is accounted for by that
    // section's override mark; it is not also a removal.
    const overridden = new Set(
      [...CourseDraftHistory.overrides(draft, snapshots).values()].map((item) => item.learnerName),
    );
    return remaining
      .filter((section) => !overridden.has(section.name))
      .map((section) => ({ id: section.id, name: section.name }));
  }

  static changeCount(
    draft: CourseDraft | null | undefined,
    snapshots?: Map<number, CourseDraftSnapshot>,
  ): number {
    const sections = CourseDraftHistory.changes(draft, snapshots);
    const marked = new Set(sections.map((change) => change.id));
    // A section whose own name is unchanged can still have moved knowledge points; it counts once.
    const knowledgePointSections = [
      ...CourseDraftHistory.knowledgePointChanges(draft, snapshots).keys(),
    ].filter((sectionId) => !marked.has(sectionId)).length;
    return (
      sections.length +
      CourseDraftHistory.removed(draft, snapshots).length +
      knowledgePointSections
    );
  }

  /**
   * Knowledge-point marks inside the sections the current AI version kept.
   *
   * The section-level pass already says a section was added or renamed; repeating that on every
   * point of a new section would fill the page with noise, so points are compared only within a
   * section that existed before. A point is matched by id first, then by name — the same identity
   * the section pass uses. Within a section the AI rewrote over the learner's own text, every
   * point that is new or reworded carries “overridden” instead of “added”/“changed”.
   */
  static knowledgePointChanges(
    draft: CourseDraft | null | undefined,
    snapshots?: Map<number, CourseDraftSnapshot>,
  ): Map<string, DraftKnowledgePointChange[]> {
    const out = new Map<string, DraftKnowledgePointChange[]>();
    const current = CourseDraftHistory.current(draft);
    const previous = CourseDraftHistory.previous(draft);
    if (!current || !previous || current.author !== "ai") return out;
    const currentSections = snapshotOf(draft, current.version, snapshots)?.outline;
    const previousSections = snapshotOf(draft, previous.version, snapshots)?.outline;
    if (!currentSections || !previousSections) return out;
    const overrides = CourseDraftHistory.overrides(draft, snapshots);
    const learner = [...CourseDraftHistory.versions(draft)]
      .reverse()
      .find((item) => item.author === "user");
    const learnerSections = learner
      ? snapshotOf(draft, learner.version, snapshots)?.outline
      : undefined;
    // pairs() keys by the previous section id; this turns it into “current section -> before”.
    const previousByCurrent = new Map(
      [...pairs(previousSections, currentSections).matched.entries()].map(
        ([previousId, section]) =>
          [section.id, previousSections.find((item) => item.id === previousId)] as const,
      ),
    );
    for (const section of currentSections) {
      const before = previousByCurrent.get(section.id);
      if (!before) continue;
      const override = overrides.get(section.id);
      // The learner's own version of an overridden section is what “overridden” is measured
      // against — otherwise the AI's own previous outline would read as the learner's work.
      const written = override
        ? (learnerSections?.find((item) => item.id === section.id) ??
          learnerSections?.find((item) => item.name === override.learnerName))
        : undefined;
      const base = written ?? before;
      const byId = new Map(base.knowledge_points.map((point) => [point.id, point]));
      const byName = new Map(base.knowledge_points.map((point) => [point.name, point]));
      const changes: DraftKnowledgePointChange[] = [];
      for (const point of section.knowledge_points) {
        const earlier = byId.get(point.id) ?? byName.get(point.name);
        if (!earlier) {
          changes.push({
            id: point.id,
            sectionId: section.id,
            kind: override ? "over" : "add",
            name: point.name,
            previousName: "",
          });
        } else if (earlier.name !== point.name || (earlier.can_do ?? "") !== (point.can_do ?? "")) {
          changes.push({
            id: point.id,
            sectionId: section.id,
            kind: override ? "over" : "chg",
            name: point.name,
            previousName: earlier.name,
          });
        }
      }
      if (changes.length) out.set(section.id, changes);
    }
    return out;
  }

  /** The name the learner wrote for a section the AI overrode, or null. */
  static learnerName(
    draft: CourseDraft | null | undefined,
    sectionId: string,
    snapshots?: Map<number, CourseDraftSnapshot>,
  ): string | null {
    return CourseDraftHistory.overrides(draft, snapshots).get(sectionId)?.learnerName ?? null;
  }

  /**
   * The one-line summary a save keeps in the conversation. `before` is the saved outline, `after`
   * the learner's working copy; both carry the ids the learner edit keeps.
   */
  static editSummary(
    before: readonly MapModule[],
    after: readonly MapModule[],
    materialsChanged: boolean,
    t: (key: string, vars?: Record<string, unknown>) => string,
  ): string {
    const parts: string[] = [];
    const beforeById = new Map(before.map((section) => [section.id, section]));
    // Reorder is computed over the sequence of ids that survive on both sides, so deleting a
    // section (which shifts every later position) is not mistaken for reordering the rest.
    const beforeIds = before.map((section) => section.id);
    const afterIds = after.map((section) => section.id);
    const afterIdSet = new Set(afterIds);
    const beforeIdSet = new Set(beforeIds);
    const beforeCommon = beforeIds.filter((id) => afterIdSet.has(id));
    const afterCommon = afterIds.filter((id) => beforeIdSet.has(id));
    const beforePos = new Map(beforeCommon.map((id, index) => [id, index]));
    after.forEach((section, index) => {
      const previous = beforeById.get(section.id);
      if (!previous) {
        parts.push(t("Added “{{name}}”", { name: section.name }));
      } else if (previous.name !== section.name) {
        parts.push(t("Section {{index}} title", { index: index + 1 }));
      } else if (afterCommon.indexOf(section.id) !== beforePos.get(section.id)) {
        parts.push(t("Reordered “{{name}}”", { name: section.name }));
      }
    });
    before.forEach((section, index) => {
      if (!after.some((item) => item.id === section.id)) {
        parts.push(t("Removed section {{index}}", { index: index + 1 }));
      }
    });
    if (materialsChanged) parts.push(t("Materials and knowledge bases"));
    const unique = [...new Set(parts)];
    if (!unique.length) return "";
    return t("You edited the draft: {{changes}}", {
      changes: unique.join(t("draft edit separator")),
    });
  }

}
