import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect } from "vitest";
import { CourseDraftCard } from "@/components/space/learning/CourseDraftCard";
import {
  type CourseDraft, type CourseDraftCandidate, type CourseDraftSnapshot, type CourseDraftVersion,
} from "@/lib/course-api";
import type { MapModule } from "@/lib/learning-api";
import { mocks } from "./course-draft-menu-mocks";

export { mocks };

// Local wall-clock 09:07, so the list's HH:MM reads 09:07 in whatever time zone the runner uses.
export const AT_0907 = new Date(2026, 10, 18, 9, 7).getTime() / 1000;

export function section(id: string, name: string): MapModule {
  return {
    id,
    name,
    objective: "",
    order: 0,
    mastered: 0,
    total: 1,
    knowledge_points: [
      {
        id: `${id}-kp`,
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

export function snapshot(outline: MapModule[], name = "信号与系统"): CourseDraftSnapshot {
  return {
    name,
    outline: outline.map((item, index) => ({
      id: item.id,
      name: item.name,
      objective: item.objective,
      order: index,
      knowledge_points: item.knowledge_points.map((point) => ({
        id: point.id,
        name: point.name,
        type: point.type,
        prerequisite_ids: point.prerequisite_ids,
        topic_source_ids: point.topic_source_ids,
      })),
    })),
    sources: [],
  };
}

export function version(
  number: number,
  author: "ai" | "user",
  outline: MapModule[],
  created = AT_0907,
  summary = "",
): CourseDraftVersion {
  return {
    version: number,
    author,
    summary,
    created_at: created,
    current: false,
    snapshot: snapshot(outline),
  };
}

export function draft(overrides: Partial<CourseDraft> = {}): CourseDraft {
  const outline = overrides.outline ?? [section("s1", "绪论"), section("s2", "傅里叶变换")];
  const versions = overrides.versions ?? [version(1, "ai", outline)];
  return {
    path_id: "path_1",
    path_revision: 4,
    course: {
      course_id: "crs_1",
      canonical_name: "信号与系统",
      discipline: "engineering",
      path_status: "designing",
      books: [],
      revision: 1,
    },
    outline,
    groups: [
      {
        group: "textbook",
        candidates: [
          {
            id: "cand_1",
            group: "textbook",
            kb_name: "signals_tb",
            title: "Signals and Systems",
            source_kind: "knowledge_base",
            source_id: "signals_tb",
            recommended: true,
            checked: true,
          },
        ],
      },
      { group: "exercise", candidates: [] },
      { group: "upload", candidates: [] },
    ],
    attached: [],
    ranker: "jev",
    versions,
    version: versions[versions.length - 1].version,
    user_modified: versions[versions.length - 1].author === "user",
    ...overrides,
  };
}

export function material(id: string, overrides: Partial<CourseDraftCandidate> = {}): CourseDraftCandidate {
  return {
    id,
    group: "textbook",
    kb_name: "signals_tb",
    title: `教材 ${id}`,
    source_kind: "file",
    source_id: `doc_${id}`,
    recommended: false,
    checked: false,
    ...overrides,
  };
}

export function card() {
  return document.querySelector<HTMLElement>("[data-course-draft-card]")!;
}

/** The stretched body button: the whole card surface that opens the draft. */
export function cardBody() {
  return card().querySelector<HTMLButtonElement>("[data-course-draft-open]")!;
}

export function dialog() {
  return screen.getByRole("dialog");
}

export async function renderCard(overrides: Partial<CourseDraft> = {}) {
  mocks.fetchDraft.mockResolvedValue(draft(overrides));
  render(<CourseDraftCard pathId="path_1" revision={1} sessionId="sess_1" />);
  await waitFor(() => expect(card()).toBeInTheDocument());
}

export async function openPanel(overrides: Partial<CourseDraft> = {}) {
  await renderCard(overrides);
  fireEvent.click(cardBody());
  await waitFor(() => expect(dialog()).toBeInTheDocument());
  return dialog();
}

export function resetCourseDraftMenuApi() {
  for (const mock of Object.values(mocks)) mock.mockReset();
  mocks.fetchDraft.mockResolvedValue(draft());
  mocks.fetchVersion.mockImplementation(async (_pathId: string, number: number) =>
    version(number, "ai", []),
  );
  mocks.confirm.mockResolvedValue({ course: {} });
  mocks.abandon.mockResolvedValue({ abandoned: true, path_id: "path_1", course_id: "crs_1" });
  mocks.saveOutline.mockResolvedValue({});
  mocks.toggleCandidate.mockResolvedValue(draft());
  mocks.removeSource.mockResolvedValue(draft());
  mocks.restore.mockResolvedValue(draft());
  mocks.listLibraryBooks.mockResolvedValue([]);
}
