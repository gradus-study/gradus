// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { hydrateMessages } from "@/core/turn/saved-conversation";
import type { SessionMessage } from "@/core/turn/session-message";
import { buildStartTurnInput } from "@/core/turn/start-turn-command";
import { ChatMessageList } from "@/features/chat/messages";
import { initI18n } from "@/i18n/init";

initI18n("en");

it.each([false, true])("shows the saved answer without a live card (grade present: %s)", async (graded) => {
  const row = (id: number, role: "user" | "assistant", extra = {}): SessionMessage => ({
    id, session_id: "s1", role, content: "", attachments: [], events: [],
    created_at: id, parent_message_id: id > 1 ? id - 1 : null, ...extra,
  });
  const event = (metadata: Record<string, unknown>) => ({
    type: "tool_result" as const, source: "mastery", stage: "", content: "",
    metadata: { tool_metadata: metadata }, session_id: "s1", turn_id: "t1",
    seq: 1, timestamp: 0,
  });
  const messages = hydrateMessages([
    row(1, "assistant", { events: [event({ mastery_question: {
      question_id: "q1", question_type: "choice", prompt: "Historical question",
      options: [{ label: "A", body: "First" }, { label: "B", body: "Second" }],
    } })] }),
    row(2, "user", { content: "B", metadata: { request_snapshot: {
      content: "B", masteryAnswer: { question_id: "q1", text: "B" },
      masterySkip: { question_id: "another" },
    } } }),
    ...(graded ? [row(3, "assistant", { events: [event({ mastery_grade: {
      result: { question_id: "q1", is_correct: true, explanation: "Historical feedback" },
    } })] })] : []),
  ]);
  expect(messages[1].historicalMasteryAnswer).toMatchObject({ questionId: "q1", text: "B" });
  expect(messages[1].requestSnapshot).not.toHaveProperty("masteryAnswer");
  expect(messages[1].requestSnapshot).not.toHaveProperty("masterySkip");
  render(<ChatMessageList messages={messages} isStreaming={false}
    onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined} />);
  expect(await screen.findByText("Historical question")).toBeInTheDocument();
  // The saved answer appears both as the user's message and on its question.
  expect(screen.getAllByText("B").length).toBeGreaterThanOrEqual(2);
  if (graded) expect(screen.getByText("Historical feedback")).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "Submit" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Skip this one" })).toBeNull();
  const retried = buildStartTurnInput({
    ...messages[1].requestSnapshot!, content: "B", attachments: [],
  });
  expect(retried.content).toBe("B");
  expect(retried).not.toHaveProperty("mastery_answer");
  expect(retried).not.toHaveProperty("mastery_skip");
});

it.each([false, true])("restores every grouped answer with only partial verdicts: %s", async (partial) => {
  const event = (payload: Record<string, unknown>) => ({
    type: "tool_result" as const, source: "mastery", stage: "", content: "",
    metadata: { tool_metadata: payload }, session_id: "s1", turn_id: "t1",
    seq: 1, timestamp: 0,
  });
  const row = (id: number, role: "user" | "assistant", extra = {}): SessionMessage => ({
    id, session_id: "s1", role, content: "", attachments: [], events: [],
    created_at: id, parent_message_id: id > 1 ? id - 1 : null, ...extra,
  });
  const messages = hydrateMessages([
    row(1, "assistant", { events: [event({ mastery_question: {
      question_id: "group", question_type: "group", prompt: "Historical group",
      questions: [
        { question_id: "a", prompt: "First historical part", question_type: "short" },
        { question_id: "b", prompt: "Second historical part", question_type: "short" },
      ],
    } })] }),
    row(2, "user", { content: "Two saved answers", metadata: { request_snapshot: {
      content: "Two saved answers", masteryAnswer: {
        question_id: "group", text: "Two saved answers",
        answers: { a: "Saved alpha answer", b: "Saved beta answer" },
      },
    } } }),
    ...(partial ? [row(3, "assistant", { events: [event({ mastery_grade: {
      result: { question_id: "group", question_type: "group", complete: false, results: [
        { question_id: "a", is_correct: true, explanation: "Only the first was graded" },
      ] },
    } })] })] : []),
  ]);
  render(<ChatMessageList messages={messages} isStreaming={false}
    onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined} />);
  expect(await screen.findByText("Saved alpha answer")).toBeInTheDocument();
  expect(screen.getByText("Saved beta answer")).toBeInTheDocument();
  if (partial) expect(screen.getByText("Only the first was graded")).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "Submit" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Review or challenge this assessment" })).toBeNull();
});
