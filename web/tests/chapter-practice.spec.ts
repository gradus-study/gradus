// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The chapter practice set: deduplicated, newest first,
 * trimmed to the count; an empty chapter stays empty, and one failing
 * knowledge point does not sink the others.
 */
import { beforeEach, expect, it, vi } from "vitest";

import { loadChapterQuestionIds } from "@/lib/chapter-practice";
import type { MapModule } from "@/lib/learning-api";
import { listNotebookEntries, type NotebookEntryListResponse } from "@/lib/notebook-api";

vi.mock("@/lib/notebook-api", () => ({ listNotebookEntries: vi.fn() }));

function chapter(points: string[]) {
  return {
    knowledge_points: points.map(id => ({ id })),
  } as unknown as MapModule;
}

function page(items: [number, number][]) {
  return {
    items: items.map(([id, created_at]) => ({ id, created_at })),
    total: items.length,
  } as unknown as NotebookEntryListResponse;
}

beforeEach(() => {
  vi.clearAllMocks();
});

it("merges knowledge points, dedupes ids, keeps the newest, and trims to the count", async () => {
  vi.mocked(listNotebookEntries)
    .mockResolvedValueOnce(page([[1, 10], [2, 30]]))
    .mockResolvedValueOnce(page([[2, 99], [3, 20], [4, 5]]));
  const ids = await loadChapterQuestionIds("path-1", chapter(["kp-a", "kp-b"]), 3);
  expect(ids).toEqual([2, 3, 1]);
  expect(listNotebookEntries).toHaveBeenCalledTimes(2);
  expect(listNotebookEntries).toHaveBeenCalledWith({
    mastery_path_id: "path-1",
    knowledge_point_id: "kp-a",
    sort: "recent",
    limit: 3,
  });
  expect(listNotebookEntries).toHaveBeenCalledWith({
    mastery_path_id: "path-1",
    knowledge_point_id: "kp-b",
    sort: "recent",
    limit: 3,
  });
});

it("a chapter without knowledge points returns an empty set, never the whole path", async () => {
  expect(await loadChapterQuestionIds("path-1", chapter([]), 5)).toEqual([]);
  expect(await loadChapterQuestionIds("path-1", chapter([""]), 5)).toEqual([]);
  expect(listNotebookEntries).not.toHaveBeenCalled();
});

it("one failing knowledge point still leaves the others usable", async () => {
  vi.mocked(listNotebookEntries)
    .mockRejectedValueOnce(new Error("network down"))
    .mockResolvedValueOnce(page([[9, 50], [8, 40]]));
  expect(await loadChapterQuestionIds("path-1", chapter(["kp-a", "kp-b"]), 5)).toEqual([9, 8]);
});

it("throws only when every knowledge point read failed", async () => {
  vi.mocked(listNotebookEntries)
    .mockRejectedValueOnce(new Error("network down"))
    .mockRejectedValueOnce(new Error("network down"));
  await expect(loadChapterQuestionIds("path-1", chapter(["kp-a", "kp-b"]), 5)).rejects.toThrow(
    "Every chapter question read failed",
  );
});
