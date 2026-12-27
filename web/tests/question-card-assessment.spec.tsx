// MIT-licensed project file (not derived from DeepTutor sources).
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import QuestionCard from "@/components/space/question-bank/QuestionCard";
import { initI18n } from "@/i18n/init";
import type { NotebookEntry } from "@/lib/notebook-api";

initI18n("en");

function makeEntry(overrides: Partial<NotebookEntry> = {}): NotebookEntry {
  return {
    id: 1,
    session_id: "session-1",
    session_title: "Algebra",
    turn_id: "turn-1",
    question_id: "q-1",
    source: "mastery_path",
    material_id: "",
    material_title: "",
    section_id: "",
    section_title: "",
    question: "What is 2 + 2?",
    question_type: "short_answer",
    options: {},
    user_answer: "4",
    correct_answer: "4",
    is_correct: true,
    result: "correct",
    explanation: "",
    difficulty: "easy",
    score_trend: "new",
    resolved: false,
    bookmarked: false,
    followup_session_id: "",
    created_at: 1_700_000_000,
    updated_at: 1_700_000_000,
    categories: [],
    ...overrides,
  };
}

function renderCard(entry: NotebookEntry) {
  return render(
    <ul>
      <QuestionCard
        entry={entry}
        categories={[]}
        selected={false}
        disabled={false}
        onToggleSelected={vi.fn()}
        onToggleResolved={vi.fn()}
        onDelete={vi.fn()}
        onFile={vi.fn(async () => true)}
        onUnfile={vi.fn(async () => true)}
        onCreateAndFile={vi.fn(async () => true)}
      />
    </ul>,
  );
}

it("renders partial, ungraded, and Focus Check badges without marking non-incorrect answers wrong", () => {
  const { rerender } = renderCard(
    makeEntry({
      result: "partial",
      is_correct: false,
      assessment_type: "focus_check",
      user_answer: "Half credit response",
    }),
  );

  expect(screen.getByText("Partially Correct")).toBeInTheDocument();
  expect(screen.getByText("Focus Check")).toBeInTheDocument();
  expect(screen.getByText("Your Answer")).toBeInTheDocument();
  expect(screen.queryByText("Your Answer ✗")).not.toBeInTheDocument();

  rerender(
    <ul>
      <QuestionCard
        entry={makeEntry({
          result: "ungraded",
          is_correct: false,
          user_answer: "Pending review",
        })}
        categories={[]}
        selected={false}
        disabled={false}
        onToggleSelected={vi.fn()}
        onToggleResolved={vi.fn()}
        onDelete={vi.fn()}
        onFile={vi.fn(async () => true)}
        onUnfile={vi.fn(async () => true)}
        onCreateAndFile={vi.fn(async () => true)}
      />
    </ul>,
  );

  expect(screen.getByText("Not Graded")).toBeInTheDocument();
  expect(screen.getByText("Your Answer")).toBeInTheDocument();
  expect(screen.queryByText("Your Answer ✗")).not.toBeInTheDocument();
});

it("marks the learner pick and reference option whether stored as letter or full text", () => {
  const options = {
    A: "Add shade along narrow streets.",
    B: "Remove trees from wide streets.",
  };

  const { rerender } = renderCard(
    makeEntry({
      question_type: "single_choice",
      options,
      user_answer: "B",
      correct_answer: "A",
      is_correct: false,
      result: "incorrect",
    }),
  );

  const optionARow = screen.getByText("A.").closest("div")!;
  const optionBRow = screen.getByText("B.").closest("div")!;
  expect(within(optionARow).getByText(/Correct/)).toBeInTheDocument();
  expect(within(optionBRow).getByText(/Your pick/)).toBeInTheDocument();

  rerender(
    <ul>
      <QuestionCard
        entry={makeEntry({
          question_type: "single_choice",
          options,
          user_answer: "Remove trees from wide streets.",
          correct_answer: "Add shade along narrow streets.",
          is_correct: false,
          result: "incorrect",
        })}
        categories={[]}
        selected={false}
        disabled={false}
        onToggleSelected={vi.fn()}
        onToggleResolved={vi.fn()}
        onDelete={vi.fn()}
        onFile={vi.fn(async () => true)}
        onUnfile={vi.fn(async () => true)}
        onCreateAndFile={vi.fn(async () => true)}
      />
    </ul>,
  );

  const refreshedA = screen.getByText("A.").closest("div")!;
  const refreshedB = screen.getByText("B.").closest("div")!;
  expect(within(refreshedA).getByText(/Correct/)).toBeInTheDocument();
  expect(within(refreshedB).getByText(/Your pick/)).toBeInTheDocument();
});
