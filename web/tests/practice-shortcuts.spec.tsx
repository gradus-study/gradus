// Modified by the Gradus project, 2026.
/**
 * Practice cards from the keyboard: 1–4 choose an option, Enter checks or
 * advances, and a text-answer box keeps every key to itself.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { beforeEach, expect, it, vi } from "vitest";

import { PracticeSession } from "@/components/learning/practice/PracticeSession";
import { usePracticeShortcuts } from "@/hooks/usePracticeShortcuts";
import { initI18n } from "@/i18n/init";
import * as api from "@/lib/practice-api";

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

const choice = {
  entry: {
    id: 8,
    session_id: "lesson",
    session_title: "Lesson",
    turn_id: "",
    question_id: "q1",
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
    question: "Which ocean?",
    options: { A: "Pacific", B: "Atlantic", C: "Indian", D: "Arctic" },
    correct_answer: "B",
    explanation: "Reference explanation",
    question_type: "single_choice",
  },
  state: { version: 2, review_count: 1, is_mistake: true, due_at: 100 },
} as Awaited<ReturnType<typeof api.getPracticeQuestion>>;

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.getPracticeQuestion).mockResolvedValue(choice);
  vi.mocked(api.checkPracticeAnswer).mockResolvedValue({ correct: true });
  vi.mocked(api.savePracticeReview).mockResolvedValue({
    due_at: 200000,
    is_mistake: true,
    correct: true,
    rating: "good",
  });
});

it("numbers the options and picks one with 1–4, then Enter checks and advances", async () => {
  render(<PracticeSession ids={[8]} onClose={vi.fn()} />);
  await screen.findByText("Which ocean?");
  expect(screen.getByText("Press 1–4 to choose an answer, Enter to check.")).toBeInTheDocument();
  expect(screen.getByText("4")).toHaveAttribute("aria-hidden", "true");

  fireEvent.keyDown(window, { key: "2" });
  expect(screen.getByRole("radio", { name: /Atlantic/ })).toBeChecked();
  fireEvent.keyDown(window, { key: "Enter" });
  await waitFor(() => expect(api.checkPracticeAnswer).toHaveBeenCalledWith(8, "B", undefined));
  await screen.findByText("Reference explanation");
  expect(screen.getByText("Press Enter for the next question.")).toBeInTheDocument();

  fireEvent.keyDown(window, { key: "Enter" });
  await waitFor(() =>
    expect(api.savePracticeReview).toHaveBeenCalledWith(
      8,
      expect.objectContaining({ answer: "B", rating: "good" }),
      undefined,
    ),
  );
});

it("leaves Enter and the number keys to a text-answer box", async () => {
  vi.mocked(api.getPracticeQuestion).mockResolvedValue({
    ...choice,
    entry: { ...choice.entry, options: {}, question_type: "short_answer" },
  } as Awaited<ReturnType<typeof api.getPracticeQuestion>>);
  render(<PracticeSession ids={[8]} onClose={vi.fn()} />);
  const box = await screen.findByRole("textbox", { name: "Your answer" });
  box.focus();
  fireEvent.keyDown(box, { key: "1" });
  fireEvent.keyDown(box, { key: "Enter" });
  expect(api.checkPracticeAnswer).not.toHaveBeenCalled();
  expect(box).toHaveFocus();
});

/**
 * Stands in for a card that has just committed its options. The layout effect
 * fires in the same commit as the hook's own layout effect, before passive
 * effects run, which is the moment a fast keypress could arrive.
 */
function ShortcutProbe({
  optionCount,
  onChoose,
}: {
  optionCount: number;
  onChoose: (index: number) => void;
}) {
  usePracticeShortcuts({ optionCount, onChoose });
  useLayoutEffect(() => {
    if (optionCount === 0) return;
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "3", bubbles: true }));
  }, [optionCount]);
  return null;
}

it("handles a key pressed in the same commit that loads the options", () => {
  const onChoose = vi.fn();
  const { rerender } = render(<ShortcutProbe optionCount={0} onChoose={onChoose} />);

  rerender(<ShortcutProbe optionCount={4} onChoose={onChoose} />);

  expect(onChoose).toHaveBeenCalledTimes(1);
  expect(onChoose).toHaveBeenCalledWith(2);
});
