// MIT-licensed project file (not derived from DeepTutor sources).
// The messages of a conversation in which another version than the one on screen is being answered.
import { act, fireEvent, render, screen } from "@testing-library/react";
import type { ComponentProps } from "react";
import { afterEach, expect, it, vi } from "vitest";

import QueuedMessages from "@/features/chat/components/QueuedMessages";
import { ChatMessageList } from "@/features/chat/messages";
import { initI18n } from "@/i18n/init";
import { apiFetch } from "@/core/http/client";

initI18n("en");
vi.mock("@/core/http/client", async (original) => ({
  ...(await original<typeof import("@/core/http/client")>()),
  // The learner's settings turn reading aloud on; speech itself never answers.
  apiFetch: vi.fn((url: string) =>
    new URL(url, "http://localhost").pathname === "/api/settings"
      ? Promise.resolve(Response.json({ ui: { voice_autoplay: true } }))
      : new Promise(() => {})),
}));
/** What was asked to be read aloud. */
const read = () => vi.mocked(apiFetch).mock.calls.flatMap(([, init]) =>
  typeof init?.body === "string" && init.body.includes("answer") ? [init.body] : []);

afterEach(async () => {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
  vi.useRealTimers();
});

const list = (over: Partial<ComponentProps<typeof ChatMessageList>>) => (
  <ChatMessageList isStreaming={false} sessionId="a" conversationKey="a"
    onCopyAssistantMessage={async () => undefined} onRegenerateMessage={() => undefined}
    onDeleteTurn={() => undefined} onEditMessage={async () => false}
    messages={[
      { id: 1, role: "user", content: "Old question", parentMessageId: null },
      { id: 2, role: "assistant", content: "Old answer", parentMessageId: 1 },
      { id: 3, role: "user", content: "New question", parentMessageId: null },
      { id: 4, role: "assistant", content: "New answer", parentMessageId: 3 },
    ]} {...over} />
);

it("reads an answer aloud when it is finished, not when another version comes on screen", async () => {
  vi.useFakeTimers();
  const { rerender } = render(list({ isStreaming: true }));
  rerender(list({ selectedBranches: { null: 1 }, isConversationBusy: true }));
  expect(screen.getByText("Old answer")).toBeInTheDocument();
  await act(async () => {
    await Promise.resolve();
  });
  expect(read()).toEqual([]);

  rerender(list({ isStreaming: true }));
  rerender(list({}));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(20);
  });
  expect(read()).toEqual([expect.stringContaining("New answer")]);
});

it("offers to delete nothing while another version is answered", () => {
  const { rerender } = render(list({ selectedBranches: { null: 1 } }));
  expect(screen.getByRole("button", { name: /delete/i })).toBeInTheDocument();
  rerender(list({ selectedBranches: { null: 1 }, isConversationBusy: true }));
  expect(screen.queryByRole("button", { name: /delete/i })).toBeNull();
});

it("opens the editor again with the wording that was not sent, until it is given up", () => {
  const forget = vi.fn();
  const { rerender } = render(list({
    unsentEdit: { questionId: 3, text: "Newer question" }, onForgetUnsentEdit: forget,
  }));
  expect(screen.getByDisplayValue("Newer question")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("The edit could not be sent.");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(forget).toHaveBeenCalledOnce();
  rerender(list({ unsentEdit: null }));
  expect(screen.queryByDisplayValue("Newer question")).toBeNull();
});

it("says which waiting message is for another version", () => {
  render(<QueuedMessages isStreaming onWithdraw={() => undefined} messages={[
    { id: "a", content: "Here", send: ["Here"], steerable: false, offeredTo: null },
    { id: "b", content: "There", send: ["There"], steerable: false, offeredTo: null,
      isForOtherVersion: true },
    { id: "c", content: "Nowhere", send: ["Nowhere"], steerable: false, offeredTo: null,
      isQuestionGone: true },
  ]} />);
  const [here, there, nowhere] = screen.getAllByRole("listitem");
  expect(here).toHaveTextContent("Sent after this reply");
  expect(there).toHaveTextContent("Sent when you go back to that version");
  expect(nowhere).toHaveTextContent("Can't be sent: its question was not found. You can remove it.");
});
