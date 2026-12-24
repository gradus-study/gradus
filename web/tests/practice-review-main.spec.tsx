// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Review in the main area: the card is titled by question type,
 * the explanation follows it, and the set ends with a score plus one row per
 * question. Nothing opens in a drawer.
 */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { PracticeSession } from "@/components/learning/practice/PracticeSession";
import { initI18n } from "@/i18n/init";
import * as api from "@/lib/practice-api";
import type { NotebookEntry } from "@/lib/notebook-api";

vi.mock("next/dynamic", () => ({
  default:
    () =>
    ({ content }: { content: string }) => <div>{content}</div>,
}));
vi.mock("@/lib/practice-api", async importOriginal => ({
  ...(await importOriginal<typeof api>()),
  getPracticeQuestion: vi.fn(),
  checkPracticeAnswer: vi.fn(),
  savePracticeReview: vi.fn(),
}));

initI18n("en");

const entries: Record<number, Partial<NotebookEntry>> = {
  1: {
    question: "Which ocean is largest?",
    question_type: "single_choice",
    options: { A: "Pacific", B: "Atlantic" },
    correct_answer: "A",
    explanation: "The Pacific is the largest ocean.",
  },
  2: {
    question: "Which planet is closest to the Sun?",
    question_type: "single_choice",
    options: { A: "Venus", B: "Mercury" },
    correct_answer: "B",
    explanation: "Mercury orbits nearest the Sun.",
  },
  3: {
    question: "Which are prime?",
    question_type: "multi_choice",
    options: { A: "2", B: "3", C: "4" },
    correct_answer: "A,B",
    explanation: "Two and three are prime; four is not.",
  },
  4: {
    question: "The derivative of x squared is ____.",
    question_type: "fill_in_blank",
    options: {},
    correct_answer: "2x",
    explanation: "Bring the exponent down.",
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.getPracticeQuestion).mockImplementation(async (id: number) => ({
    entry: {
      id,
      session_id: "lesson",
      session_title: "Lesson",
      turn_id: "",
      question_id: `q${id}`,
      difficulty: "",
      user_answer: "",
      source: "deep_question",
      material_id: "",
      material_title: "",
      section_id: "",
      section_title: "",
      score_trend: "new",
      is_correct: false,
      resolved: false,
      bookmarked: false,
      followup_session_id: "",
      created_at: 100,
      updated_at: 100,
      ...entries[id],
    } as NotebookEntry,
    state: { version: 1, review_count: 0, is_mistake: false, due_at: 100 },
  }));
  vi.mocked(api.checkPracticeAnswer).mockImplementation(async (id, answer) => ({
    // Question 2 is answered wrong; every other card is answered as expected.
    correct: id === 2 ? answer === "B" : true,
  }));
  vi.mocked(api.savePracticeReview).mockImplementation(async (_id, body) => ({
    due_at: 200000,
    correct: body.rating !== "again",
    rating: body.rating,
    is_mistake: body.rating === "again",
  }));
});

it("titles cards by type, keeps review inline, and ends with score and per-question results", async () => {
  render(<PracticeSession ids={[1, 2, 3, 4]} onClose={vi.fn()} />);

  // Question 1: a radio card, explained in place, no drawer.
  expect(await screen.findByText("Which ocean is largest?")).toBeVisible();
  expect(screen.getByText("Single choice")).toBeVisible();
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: /Pacific/ }));
  fireEvent.click(screen.getByRole("button", { name: "Check and reveal answer" }));
  expect(await screen.findByText("The Pacific is the largest ocean.")).toBeVisible();
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Mastered · Next question" }));

  // Question 2: answered wrong, so it returns; skipping the second pass keeps
  // the recorded wrong answer in the summary.
  expect(await screen.findByText("Which planet is closest to the Sun?")).toBeVisible();
  fireEvent.click(screen.getByRole("radio", { name: /Venus/ }));
  fireEvent.click(screen.getByRole("button", { name: "Check and reveal answer" }));
  fireEvent.click(await screen.findByRole("button", { name: "Practice again" }));

  // Question 3: a multi-answer card.
  expect(await screen.findByText("Which are prime?")).toBeVisible();
  expect(screen.getByText("Multiple choice")).toBeVisible();
  fireEvent.click(screen.getByRole("checkbox", { name: /2/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /3/ }));
  fireEvent.click(screen.getByRole("button", { name: "Check and reveal answer" }));
  fireEvent.click(await screen.findByRole("button", { name: "Mastered · Next question" }));

  // Question 4: free text.
  expect(await screen.findByText("The derivative of x squared is ____.")).toBeVisible();
  expect(screen.getByText("Fill in the blank")).toBeVisible();
  fireEvent.change(screen.getByLabelText("Your answer"), { target: { value: "2x" } });
  fireEvent.click(screen.getByRole("button", { name: "Check and reveal answer" }));
  fireEvent.click(await screen.findByRole("button", { name: "Mastered · Next question" }));

  // The wrong question returned at the end; skipping it finishes the set.
  expect(await screen.findByText("Which planet is closest to the Sun?")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Skip for now" }));

  expect(await screen.findByRole("heading", { name: "Practice complete" })).toBeVisible();
  expect(screen.getByText("3 correct out of 4")).toBeVisible();
  const results = screen.getByRole("list", { name: "Per-question results" });
  const rows = within(results).getAllByRole("listitem");
  expect(rows).toHaveLength(4);
  expect(within(rows[0]).getByText("Correct")).toBeVisible();
  expect(within(rows[0]).getByText("Single choice")).toBeVisible();
  expect(within(rows[1]).getByText("Incorrect")).toBeVisible();
  expect(within(rows[2]).getByText("Correct")).toBeVisible();
  expect(within(rows[2]).getByText("Multiple choice")).toBeVisible();
  expect(within(rows[3]).getByText("Correct")).toBeVisible();
  expect(within(rows[3]).getByText("Fill in the blank")).toBeVisible();
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("a correct re-answer overwrites the earlier wrong row instead of adding one", async () => {
  render(<PracticeSession ids={[2]} onClose={vi.fn()} />);

  // First pass: answered wrong, so the card returns.
  expect(await screen.findByText("Which planet is closest to the Sun?")).toBeVisible();
  fireEvent.click(screen.getByRole("radio", { name: /Venus/ }));
  fireEvent.click(screen.getByRole("button", { name: "Check and reveal answer" }));
  fireEvent.click(await screen.findByRole("button", { name: "Practice again" }));

  // Second pass: answered correctly.
  // The re-queued card remounts and loads afresh; its old copy is disabled,
  // so wait for a single enabled form before answering.
  await waitFor(() => expect(screen.getByRole("radio", { name: /Mercury/ })).toBeEnabled());
  fireEvent.click(screen.getByRole("radio", { name: /Mercury/ }));
  fireEvent.click(screen.getByRole("button", { name: "Check and reveal answer" }));
  fireEvent.click(await screen.findByRole("button", { name: "Mastered · Next question" }));

  expect(await screen.findByRole("heading", { name: "Practice complete" })).toBeVisible();
  expect(screen.getByText("1 correct out of 1")).toBeVisible();
  const results = screen.getByRole("list", { name: "Per-question results" });
  const rows = within(results).getAllByRole("listitem");
  expect(rows).toHaveLength(1);
  expect(within(rows[0]).getByText("Correct")).toBeVisible();
  expect(within(rows[0]).queryByText("Incorrect")).toBeNull();
});
