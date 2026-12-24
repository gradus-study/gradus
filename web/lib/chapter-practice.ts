// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The question-bank entries a chapter's practice set can use.
 *
 * The bank already filters by course path and knowledge point and takes a
 * limit, so no server change is needed: one bounded read per knowledge point
 * in the chapter, newest first, merged and trimmed to the chosen count.
 *
 * A chapter with no knowledge points has no questions to practise: it returns
 * an empty list rather than falling back to the whole course. Reads are
 * settled independently so one failing knowledge point still leaves the
 * others usable; only a chapter where every read failed throws.
 */

import type { MapModule } from "@/lib/learning-api";
import { listNotebookEntries } from "@/lib/notebook-api";
import { clampPracticeCount } from "@/lib/practice-count";

export async function loadChapterQuestionIds(
  pathId: string,
  module: Pick<MapModule, "knowledge_points">,
  count: number,
): Promise<number[]> {
  const wanted = clampPracticeCount(count);
  const points = module.knowledge_points.map((point) => point.id).filter(Boolean);
  if (!points.length) return [];
  const seen = new Map<number, number>();
  const settled = await Promise.allSettled(
    points.map((knowledgePointId) =>
      listNotebookEntries({
        mastery_path_id: pathId || undefined,
        knowledge_point_id: knowledgePointId,
        sort: "recent",
        limit: wanted,
      }),
    ),
  );
  const pages = settled.flatMap((result) =>
    result.status === "fulfilled" ? [result.value] : [],
  );
  if (!pages.length) throw new Error("Every chapter question read failed");
  for (const page of pages) {
    for (const entry of page.items) seen.set(entry.id, entry.created_at);
  }
  return [...seen.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, wanted)
    .map(([id]) => id);
}
