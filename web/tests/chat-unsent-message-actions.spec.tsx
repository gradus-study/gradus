// Modified by the Gradus project, 2026.
import { act, render, screen, within } from "@testing-library/react";
import type { ComponentProps } from "react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";

import { ChatMessageList } from "@/features/chat/messages";
import { initI18n } from "@/i18n/init";

const supported = vi.hoisted(() => vi.fn(async () => true));
vi.mock("@/lib/session-api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/session-api")>(),
  supportsSubmissionReplacement: supported,
}));
beforeEach(() => supported.mockResolvedValue(true));

initI18n("en");

const messages = [
  { id: 1, role: "assistant" as const, content: "Earlier response", parentMessageId: null },
  { id: -2, role: "user" as const, content: "First unsent draft", parentMessageId: 1,
    failedSubmission: true, failedSubmissionId: "draft-one" },
  { id: -3, role: "user" as const, content: "Second unsent draft", parentMessageId: -2,
    failedSubmission: true, failedSubmissionId: "draft-two" },
];

it("offers per-draft local discard, without requiring an assistant placeholder", async () => {
  const user = userEvent.setup();
  const discard = vi.fn(() => true);
  const { container } = render(<ChatMessageList messages={messages} isStreaming={false}
    onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined}
    {...{ onDiscardFailedSubmission: discard }} />);
  const first = within(container.querySelector('[data-chat-message-id="-2"]') as HTMLElement);
  const second = within(container.querySelector('[data-chat-message-id="-3"]') as HTMLElement);
  await user.click(first.getByRole("button", { name: "Discard unsent draft" }));
  expect(discard).toHaveBeenCalledExactlyOnceWith(-2);
  await user.click(second.getByRole("button", { name: "Discard unsent draft" }));
  expect(discard.mock.calls).toEqual([[-2], [-3]]);
});

it("offers editing for unsent local drafts through the recovery handler", async () => {
  render(<ChatMessageList messages={messages.slice(0, 2)} isStreaming={false}
    onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined}
    onEditMessage={() => undefined} />);
  expect(await screen.findByRole("button", { name: "Edit" })).toBeInTheDocument();
  expect(screen.getByText("First unsent draft")).toBeInTheDocument();
});

it("retains the editor text until the asynchronous edit succeeds", async () => {
  const user = userEvent.setup();
  let complete!: (value: boolean) => void;
  const edit = vi.fn(() => new Promise<boolean>((resolve) => { complete = resolve; }));
  render(<ChatMessageList messages={messages.slice(0, 2)} isStreaming={false}
    onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined} onEditMessage={edit} />);
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.clear(screen.getByRole("textbox"));
  await user.type(screen.getByRole("textbox"), "Corrected draft");
  await user.click(screen.getByRole("button", { name: "Send" }));
  expect(screen.getByRole("textbox")).toHaveValue("Corrected draft");
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  await act(async () => { complete(false); });
  await vi.waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("edit could not be sent"));
  expect(screen.getByRole("textbox")).toHaveValue("Corrected draft");
  expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
});

it("retries the selected unsent row rather than the tail", async () => {
  const user = userEvent.setup();
  const retry = vi.fn(async () => true);
  const { container } = render(<ChatMessageList messages={messages} isStreaming={false}
    onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined} onRetryFailedSubmission={retry} />);
  const first = within(container.querySelector('[data-chat-message-id="-2"]') as HTMLElement);
  await user.click(first.getByRole("button", { name: "Retry" }));
  expect(retry).toHaveBeenCalledExactlyOnceWith(-2);
});

it("retains the visible copy and reports a failed discard", async () => {
  const user = userEvent.setup();
  const discard = vi.fn(async () => false);
  render(<ChatMessageList messages={messages.slice(0, 2)} isStreaming={false}
    onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined}
    {...{ onDiscardFailedSubmission: discard }} />);
  await user.click(screen.getByRole("button", { name: "Discard unsent draft" }));
  await vi.waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("could not be discarded"));
  expect(screen.getByText("First unsent draft")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Discard unsent draft" })).toBeEnabled();
});

it("leaves ordinary persisted edit available and does not offer local discard for it", () => {
  render(<ChatMessageList messages={[{ id: 2, role: "user", content: "Sent message", parentMessageId: null }]}
    isStreaming={false} onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined}
    onEditMessage={() => undefined} {...{ onDiscardFailedSubmission: () => true }} />);
  expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Discard unsent draft" })).toBeNull();
});

it("does not discard while a turn is being submitted", () => {
  render(<ChatMessageList messages={messages.slice(0, 2)} isStreaming
    onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined}
    {...{ onDiscardFailedSubmission: () => true }} />);
  expect(screen.getByRole("button", { name: "Discard unsent draft" })).toBeDisabled();
});


it("keeps retry and discard but hides draft editing on unsupported backends", async () => {
  supported.mockResolvedValue(false);
  render(<ChatMessageList messages={messages.slice(0, 2)} isStreaming={false}
    onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined}
    onEditMessage={() => undefined} onRetryFailedSubmission={async () => true}
    onDiscardFailedSubmission={() => true} />);
  await act(async () => {});
  expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
  expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Discard unsent draft" })).toBeEnabled();
});

it.each([
  { stored: false, id: -2, regenerated: 0, sentAgain: 1 },
  { stored: true, id: 5, regenerated: 1, sentAgain: 0 },
])("retries a failed turn whose question was stored: $stored", async ({ id, regenerated, sentAgain }) => {
  const regenerate = vi.fn(), resend = vi.fn();
  const requestSnapshot = { content: "q", enabledTools: [], knowledgeBases: [], language: "en" };
  render(<ChatMessageList isStreaming={false} canResendLastTurn onResendLastTurn={resend}
    onRegenerateMessage={regenerate} onCopyAssistantMessage={async () => undefined}
    messages={[
      { id, role: "user", content: "q", parentMessageId: null, requestSnapshot },
      { id: -3, role: "assistant", content: "", parentMessageId: id, events: [{
        type: "error", source: "", stage: "", content: "server error", timestamp: 1,
        metadata: { turn_terminal: true, status: "failed", retryable: true },
      }] },
    ]} />);
  await userEvent.setup().click(screen.getAllByRole("button", { name: "Retry" })[0]);
  expect([regenerate.mock.calls.length, resend.mock.calls.length]).toEqual([regenerated, sentAgain]);
});

/** The questions of one conversation at a time, as the page shows them. */
function showConversations(edit: (messageId: number, text: string) => Promise<boolean>) {
  const list = (conversationKey: string, id: number, content: string, sessionId?: string) => (
    <ChatMessageList messages={[{ id, role: "user", content, parentMessageId: null }]}
      isStreaming={false} sessionId={sessionId} conversationKey={conversationKey}
      onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined}
      onEditMessage={edit} />
  );
  const { rerender } = render(list("a", 1, "Question A", "a"));
  return (...conversation: Parameters<typeof list>) => rerender(list(...conversation));
}

async function reword(text: string) {
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.clear(screen.getByRole("textbox"));
  await user.type(screen.getByRole("textbox"), text);
  return user;
}

it("keeps an open editor in its own conversation", async () => {
  const show = showConversations(async () => true);
  await reword("Reworded A");
  // Two conversations can begin with the same words.
  show("b", 7, "Question A", "b");
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.getByText("Question A")).toBeInTheDocument();

  show("a", 1, "Question A", "a");
  expect(screen.getByRole("textbox")).toHaveValue("Reworded A");
});

it("keeps a failed edit out of the conversation that is opened meanwhile", async () => {
  let complete!: (value: boolean) => void;
  const edit = vi.fn(() => new Promise<boolean>((resolve) => { complete = resolve; }));
  const show = showConversations(edit);
  const user = await reword("Reworded A");
  await user.click(screen.getByRole("button", { name: "Send" }));
  show("b", 7, "Question B", "b");
  await act(async () => { complete(false); });
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(edit.mock.calls).toEqual([[1, "Reworded A"]]);

  show("a", 1, "Question A", "a");
  expect(screen.getByRole("textbox")).toHaveValue("Reworded A");
  expect(screen.getByRole("alert")).toHaveTextContent("edit could not be sent");
});

it.each([
  ["conversation", "b"], ["version", "a"],
])("does not close the editor when the edit in another %s goes through", async (_, key) => {
  let complete!: (value: boolean) => void;
  const show = showConversations(() => new Promise((resolve) => { complete = resolve; }));
  const user = await reword("Reworded A");
  await user.click(screen.getByRole("button", { name: "Send" }));
  show(key, 7, "Question B", key);
  await reword("Reworded B");
  await act(async () => { complete(true); });

  expect(screen.getByRole("textbox")).toHaveValue("Reworded B");
  expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
});

it("keeps the editor when a new conversation and its question get their saved ids", async () => {
  const show = showConversations(async () => true);
  show("draft", -1, "First question");
  await reword("Better question");
  show("draft", 1, "First question", "s1");

  expect(screen.getByRole("textbox")).toHaveValue("Better question");
});

it("does not put the editor over another version of the question", async () => {
  const show = showConversations(async () => true);
  await reword("Reworded A");
  show("a", 5, "Other version", "a");

  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.getByText("Other version")).toBeInTheDocument();
});

const conversations = {
  a: [
    { id: 1, role: "user" as const, content: "Question A", parentMessageId: null },
    { id: 2, role: "assistant" as const, content: "Answer A", parentMessageId: 1 },
  ],
  b: [
    { id: 7, role: "user" as const, content: "Question B", parentMessageId: null },
    { id: 8, role: "assistant" as const, content: "Answer B", parentMessageId: 7 },
  ],
};

it("does not ask to delete a turn in another conversation or another version", async () => {
  const user = userEvent.setup();
  const onDeleteTurn = vi.fn();
  const list = (conversationKey: string, shown: ComponentProps<typeof ChatMessageList>["messages"]) => (
    <ChatMessageList messages={shown} isStreaming={false} sessionId={conversationKey}
      conversationKey={conversationKey} onCopyAssistantMessage={async () => undefined}
      onRegenerateMessage={() => undefined} onDeleteTurn={onDeleteTurn} />
  );
  const { rerender } = render(list("a", conversations.a));
  await user.click(screen.getByRole("button", { name: "Delete" }));
  expect(screen.getByText("Delete this turn?")).toBeInTheDocument();

  rerender(list("b", conversations.b));
  expect(screen.queryByText("Delete this turn?")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Delete" }));
  rerender(list("b", [
    { ...conversations.b[0], id: 9 }, { ...conversations.b[1], id: 10, parentMessageId: 9 },
  ]));
  expect(screen.queryByText("Delete this turn?")).toBeNull();

  await user.click(screen.getByRole("button", { name: "Delete" }));
  await user.click(screen.getByRole("button", { name: "Delete" }));
  expect(onDeleteTurn.mock.calls).toEqual([[9]]);
});

/** One unsent message in each of two conversations. */
function showUnsent(handlers: Partial<ComponentProps<typeof ChatMessageList>>) {
  const list = (conversationKey: string) => (
    <ChatMessageList isStreaming={false} sessionId={conversationKey}
      conversationKey={conversationKey} onCopyAssistantMessage={async () => undefined}
      onRegenerateMessage={() => undefined} {...handlers}
      messages={[{
        id: conversationKey === "a" ? -1 : -2, role: "user", content: `Unsent ${conversationKey}`,
        parentMessageId: null, failedSubmission: true,
      }]} />
  );
  const { rerender } = render(list("a"));
  return () => rerender(list("b"));
}

it("does not say in another conversation that a message could not be discarded", async () => {
  const goToB = showUnsent({ onDiscardFailedSubmission: async () => false });
  await userEvent.setup().click(screen.getByRole("button", { name: "Discard unsent draft" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be discarded");
  goToB();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("does not hold back retry and discard for what another conversation is doing", async () => {
  const never = () => new Promise<boolean>(() => {});
  const goToB = showUnsent({ onDiscardFailedSubmission: never, onRetryFailedSubmission: never });
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Retry" }));
  await user.click(screen.getByRole("button", { name: "Discard unsent draft" }));
  expect(screen.getByRole("button", { name: "Discarding…" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Retry" })).toBeDisabled();
  goToB();
  expect(screen.getByRole("button", { name: "Discard unsent draft" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
});

it("does not answer the tutor in one conversation with what was written in another", async () => {
  const reply = vi.fn(async () => true);
  const list = (conversationKey: "a" | "b") => (
    <ChatMessageList isStreaming={false} sessionId={conversationKey}
      conversationKey={conversationKey} onCopyAssistantMessage={async () => undefined}
      onRegenerateMessage={() => undefined} onSubmitUserReply={reply}
      messages={[conversations[conversationKey][0], {
        ...conversations[conversationKey][1], content: "", events: [{
          type: "tool_result", source: "chat", stage: "", content: "", timestamp: 1,
          metadata: {
            tool_call_id: "call",
            tool_metadata: { ask_user: { questions: [{
              id: "q", prompt: "Which one?", options: [{ label: "The first" }],
            }] } },
          },
        }],
      }]} />
  );
  const user = userEvent.setup();
  const { rerender } = render(list("a"));
  const option = () => screen.getByRole("button", { name: /The first/ });
  await user.click(option());
  expect(option()).toHaveAttribute("aria-pressed", "true");
  rerender(list("b"));

  expect(option()).toHaveAttribute("aria-pressed", "false");
});
