// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Chapter → count → practice in the main area: the empty
 * state, partial and total load failures, and a loading row that is busy,
 * announced, and impossible to start twice.
 */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { ChapterPractice } from "@/components/learning/practice/ChapterPractice";
import { initI18n } from "@/i18n/init";
import type { MapModule } from "@/lib/learning-api";
import { listNotebookEntries, type NotebookEntryListResponse } from "@/lib/notebook-api";
import { getPracticeQuestion, type PracticeQuestion } from "@/lib/practice-api";
import { readPracticeCount } from "@/lib/practice-count";

// Only the two HTTP clients are stand-ins; the practice session is real and
// opens the card the chapter picked.
vi.mock("@/lib/notebook-api", () => ({ listNotebookEntries: vi.fn() }));
vi.mock("@/lib/practice-api", async importOriginal => ({
  ...(await importOriginal<typeof import("@/lib/practice-api")>()),
  getPracticeQuestion: vi.fn(),
}));

initI18n("en");

function chapter(id: string, name: string, points: string[]) {
  return {
    id,
    name,
    objective: "",
    order: 0,
    mastered: 0,
    total: 0,
    knowledge_points: points.map(point => ({ id: point })),
  } as unknown as MapModule;
}

function page(items: [number, number][]) {
  return {
    items: items.map(([id, created_at]) => ({ id, created_at })),
    total: items.length,
  } as unknown as NotebookEntryListResponse;
}

function question(id: number): PracticeQuestion {
  return {
    entry: {
      id,
      question: `Question ${id}`,
      question_type: "short_answer",
      options: {},
      correct_answer: "",
      explanation: "",
    },
    state: { version: 1, review_count: 0, is_mistake: false, due_at: null },
  } as unknown as PracticeQuestion;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getPracticeQuestion).mockImplementation(async id => question(id));
});

async function expectSessionOn(id: number) {
  expect(await screen.findByText(`Question ${id}`)).toBeVisible();
  expect(screen.getByText("1 remaining")).toBeVisible();
}

it("runs chapter → count → practice with the remembered default of five", async () => {
  vi.mocked(listNotebookEntries).mockResolvedValue(page([[7, 10]]));
  render(<ChapterPractice pathId="path-1" modules={[chapter("m1", "Algebra", ["kp-a"])]} />);
  fireEvent.click(screen.getByRole("button", { name: /Algebra/ }));
  const dialog = await screen.findByRole("dialog", { name: "Algebra" });
  expect(within(dialog).getByRole("radio", { name: "5" })).toHaveAttribute("aria-checked", "true");
  fireEvent.click(within(dialog).getByRole("button", { name: "Start practice" }));
  await expectSessionOn(7);
  expect(readPracticeCount("chapter")).toBe(5);
  expect(readPracticeCount("free")).toBe(5);
});

it("shows the empty state for a chapter without questions or knowledge points", async () => {
  vi.mocked(listNotebookEntries).mockResolvedValue(page([]));
  render(
    <ChapterPractice
      pathId="path-1"
      modules={[chapter("m1", "Algebra", ["kp-a"]), chapter("m2", "Geometry", [])]}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /Geometry/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Start practice" }));
  expect(await screen.findByText("No questions for this chapter yet.")).toBeVisible();
  expect(listNotebookEntries).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: /Algebra/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Start practice" }));
  expect(await screen.findByText("No questions for this chapter yet.")).toBeVisible();
  expect(listNotebookEntries).toHaveBeenCalledTimes(1);
});

it("practises the surviving knowledge point when another read fails", async () => {
  vi.mocked(listNotebookEntries)
    .mockRejectedValueOnce(new Error("network down"))
    .mockResolvedValueOnce(page([[9, 50]]));
  render(<ChapterPractice pathId="path-1" modules={[chapter("m1", "Algebra", ["kp-a", "kp-b"])]} />);
  fireEvent.click(screen.getByRole("button", { name: /Algebra/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Start practice" }));
  await expectSessionOn(9);
});

it("shows a translated error, never the raw transport message, when every read fails", async () => {
  vi.mocked(listNotebookEntries).mockRejectedValue(new Error("connect ECONNREFUSED"));
  render(<ChapterPractice pathId="path-1" modules={[chapter("m1", "Algebra", ["kp-a"])]} />);
  fireEvent.click(screen.getByRole("button", { name: /Algebra/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Start practice" }));
  expect(await screen.findByText("Could not load questions for this chapter.")).toBeVisible();
  expect(screen.queryByText(/ECONNREFUSED/)).toBeNull();
});

it("marks the loading row busy with screen-reader text and starts only once", async () => {
  let finish!: (value: NotebookEntryListResponse) => void;
  vi.mocked(listNotebookEntries).mockReturnValue(
    new Promise(resolve => {
      finish = resolve;
    }),
  );
  render(
    <ChapterPractice
      pathId="path-1"
      modules={[chapter("m1", "Algebra", ["kp-a"]), chapter("m2", "Geometry", ["kp-b"])]}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /Algebra/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Start practice" }));

  const loading = await screen.findByRole("button", { name: /Algebra/ });
  expect(loading).toHaveAttribute("aria-busy", "true");
  expect(loading).toHaveTextContent("Loading…");
  expect(screen.getByRole("button", { name: /Geometry/ })).toBeDisabled();
  // A second click while the first load is in flight must be ignored.
  fireEvent.click(loading);
  fireEvent.click(screen.getByRole("button", { name: /Geometry/ }));
  expect(listNotebookEntries).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("dialog")).toBeNull();

  await act(async () => {
    finish(page([[7, 10]]));
  });
  await expectSessionOn(7);
});
