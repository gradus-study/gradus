// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { expect, it, vi } from "vitest";

import { ChatMessageList } from "@/features/chat/messages";
import { initI18n } from "@/i18n/init";

initI18n("en");

type ListProps = ComponentProps<typeof ChatMessageList>;
type Events = NonNullable<ListProps["messages"][number]["events"]>;

const event = (
  turnId: string, type: Events[number]["type"], metadata: Record<string, unknown>,
): Events[number] => ({
  type, turn_id: turnId, source: "chat", stage: "", content: "", timestamp: 1, seq: 1, metadata,
});
const askUser = {
  questions: [{ id: "q", prompt: "Which one?", options: [{ label: "The first" }] }],
};
/** The tutor asks this in every turn; providers may count their calls from the start each time. */
const asks = (turnId: string) => event(turnId, "tool_result", {
  tool_call_id: "call", tool_metadata: { ask_user: askUser },
});
const poses = (turnId: string, questionId: string) => event(turnId, "tool_result", {
  tool_metadata: { mastery_question: {
    question_id: questionId, prompt: "Why?", question_type: "short", options: [],
  } },
});

/** One conversation, showing one version of its answer at a time. */
function showVersions(first: Parameters<typeof list>, handlers: Partial<ListProps>) {
  function list(events: Events, id: number, over: Partial<ListProps["messages"][number]> = {},
    isStreaming = false) {
    return (
      <ChatMessageList isStreaming={isStreaming} sessionId="a" conversationKey="a"
        onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined}
        {...handlers}
        messages={[
          { id: 1, role: "user", content: "Question", parentMessageId: null },
          { id, role: "assistant", content: "", parentMessageId: 1, events, ...over },
        ]} />
    );
  }
  const { rerender } = render(list(...first));
  return (...version: Parameters<typeof list>) => rerender(list(...version));
}

const option = () => screen.getByRole("button", { name: /The first/ });
const submit = () => screen.getByRole("button", { name: "Submit" });

it("does not hand in what was written for the question of another version", async () => {
  const answer = vi.fn(() => true);
  const user = userEvent.setup();
  const show = showVersions([[poses("t1", "q1")], 2], { onAnswerMasteryQuestion: answer });
  await user.type(await screen.findByRole("textbox"), "Because of one");
  show([poses("t2", "q2")], 3);

  expect(screen.getByRole("textbox")).toHaveValue("");
  expect(submit()).toBeDisabled();
});

it.each([
  ["in the text", {}],
  ["below a quiz", { capability: "deep_question", quiz: true }],
])("does not submit what was picked in another version, with the card %s", async (_, over) => {
  const reply = vi.fn(async () => true);
  const user = userEvent.setup();
  const { quiz, ...message } = over as { quiz?: boolean; capability?: string };
  const events = (turnId: string) => [asks(turnId), ...(quiz ? [event(turnId, "result", {
    summary: { results: [{ qa_pair: {
      question_id: "z", question: "Two?", question_type: "written", correct_answer: "2",
    } }] },
  })] : [])];
  const show = showVersions([events("t1"), 2, message], { onSubmitUserReply: reply });
  await user.click(option());
  show(events("t2"), 3, message);

  expect(option()).toHaveAttribute("aria-pressed", "false");
});

it("keeps the card while it is finished and saved, and says which turn it answers", async () => {
  const reply = vi.fn(async () => false);
  const user = userEvent.setup();
  const draft = event("t1", "progress", { ask_user_draft: askUser, draft_call_id: "call" });
  const show = showVersions([[draft], -2, {}, true], { onSubmitUserReply: reply });
  const written = option();
  show([draft, asks("t1")], -2, {}, true);
  expect(option()).toBe(written);
  await user.click(option());
  show([draft, asks("t1")], 2);
  expect(option()).toHaveAttribute("aria-pressed", "true");

  await user.click(submit());
  expect(reply).toHaveBeenCalledExactlyOnceWith({
    text: "The first", answers: [{ questionId: "q", text: "The first" }], turnId: "t1",
  });
  expect(await screen.findByText(/your answer could not be sent/)).toBeInTheDocument();
});
