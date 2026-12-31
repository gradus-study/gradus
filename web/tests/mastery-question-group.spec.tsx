// Modified by the Gradus project, 2026.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MasteryQuestionCard } from "@/components/chat/home/MasteryQuestionCard";
import { ChatMessageList } from "@/features/chat/messages";
import type { StreamEvent } from "@/core/turn/protocol";
import { initI18n } from "@/i18n/init";
import type { UserReplyPayload } from "@/hooks/use-card-submission";
import {
  collectMasteryGrades,
  collectMasteryAnswerRejections,
  extractMasteryQuestion,
} from "@/lib/mastery-question";

initI18n("en");

const leaf = (id: string) => ({
  question_id: id,
  prompt: id === "part-a" ? "Select the matching description." : "Explain the distinction.",
  question_type: id === "part-a" ? "choice" : "short",
  objective: { id: `objective-${id}`, name: `Objective ${id}` },
  difficulty: "easy",
  attempt: 1,
  options: id === "part-a" ? [{ label: "A", body: "Matching description" }] : [],
  allow_free_text: true,
});

const group = {
  question_id: "group-1",
  question_type: "group",
  prompt: "Answer both parts.",
  questions: [leaf("part-a"), leaf("part-b")],
};

const event = (payload: Record<string, unknown>): StreamEvent => ({
  type: "tool_result", source: "mastery", stage: "responding", content: "",
  metadata: { tool_metadata: payload }, session_id: "session-1",
  turn_id: "turn-1", seq: 1, timestamp: 0,
});

const question = () => extractMasteryQuestion([event({ mastery_question: group })])!;

describe("grouped mastery assessment", () => {

  it("normalizes two independent questions and drops private keys", () => {
    const normalized = question();
    expect(normalized).toMatchObject({
      questionId: "group-1", questionType: "group",
      questions: [{ questionId: "part-a" }, { questionId: "part-b" }],
    });
    const withPrivateKeys = extractMasteryQuestion([event({ mastery_question: {
      ...group, expected_answer: "private parent key",
      questions: group.questions.map((part) => ({ ...part, expected_answer: "private child key" })),
    } })]);
    expect(JSON.stringify(withPrivateKeys)).not.toContain("private");
  });

  it("clears old rejection on partial acknowledgement, but keeps a later rejection", () => {
    const rejected = event({ mastery_answer_rejected: { question_id: "group-1" } });
    const acknowledged = event({ mastery_grade: { result: { question_id: "group-1",
      question_type: "group", complete: false, is_correct: null, results: [
        { question_id: "part-a", is_correct: true, learner_answer: "A" },
      ] } } });
    expect(collectMasteryAnswerRejections([{ events: [rejected, acknowledged] }]).size).toBe(0);
    expect(collectMasteryAnswerRejections([{ events: [acknowledged, rejected] }]).has("group-1")).toBe(true);
  });

  it("rejects duplicate, nested, or incomplete group identities", () => {
    for (const questions of [[leaf("part-a")], [leaf("part-a"), leaf("part-a")],
      [leaf("part-a"), group]]) {
      expect(extractMasteryQuestion([event({ mastery_question: { ...group, questions } })])).toBeNull();
    }
  });

  it("reconstructs independent mixed verdicts on reload, without an editable parent", () => {
    const grades = collectMasteryGrades([{ events: [event({ mastery_grade: {
      result: { question_id: "group-1", question_type: "group", is_correct: false,
        results: [
          { question_id: "part-a", is_correct: true, learner_answer: "A", correct_label: "A", explanation: "First part understood." },
          { question_id: "part-b", is_correct: false, learner_answer: "Incorrect distinction", explanation: "Second part needs correction." },
        ] },
    } })] }]);
    expect(grades.get("part-a")?.isCorrect).toBe(true);
    expect(grades.get("part-b")?.isCorrect).toBe(false);
    const { unmount } = render(<MasteryQuestionCard question={question()} grade={grades.get("group-1")!} submittedAnswer="" />);
    expect(screen.getByText("Correct")).toBeInTheDocument();
    expect(screen.getByText("Not quite")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Submit" })).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
    unmount();
    render(<MasteryQuestionCard question={question()} grade={grades.get("group-1")!} submittedAnswer="" />);
    expect(screen.getByText("First part understood.")).toBeInTheDocument();
    expect(screen.getByText("Second part needs correction.")).toBeInTheDocument();
  });

  it("shows each historical leaf verdict without a regrade action", async () => {
    render(<MasteryQuestionCard question={question()} grade={{
      questionId: "group-1", isCorrect: false, learnerAnswer: "", correctLabel: "", correctBody: "", explanation: "",
      results: [
        { questionId: "part-a", isCorrect: true, learnerAnswer: "A", correctLabel: "A", correctBody: "", explanation: "Confirmed." },
        { questionId: "part-b", isCorrect: false, learnerAnswer: "Tentative", correctLabel: "", correctBody: "", explanation: "Evidence uncertain.", result: "ungraded" },
      ],
    }} submittedAnswer="" />);
    expect(screen.getByText("Correct")).toBeInTheDocument();
    expect(screen.getByText("Ungraded — mastery unchanged")).toBeInTheDocument();
    expect(screen.queryByText("Not quite")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });
});
