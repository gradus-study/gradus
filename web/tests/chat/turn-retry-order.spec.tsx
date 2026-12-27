// MIT-licensed project file (not derived from DeepTutor sources).
// Retrying and rewording unsent messages preserves their request, place and visible state.
import { observeShown } from "./helpers/turn-order";

import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Socket, admit, chat, cleanupTurnOrder, comeBack, confirmStop, done, event, failed, giveUp, inlinePhoto, lastStarted, open, pass, saved, send, server, setupTurnOrder, started, step, uploaded } from "./helpers/turn-order";

vi.mock("@/lib/notifications", () => ({ notify: vi.fn() }));
let shown: { failed: boolean; questions: number; returned: string | null }[] = [];
beforeEach(() => {
  shown = [];
  observeShown(() => shown);
  setupTurnOrder();
});
afterEach(cleanupTurnOrder);

it("keeps a reworded message on screen until the composer has it back", async () => {
  Socket.reachable = false;
  await open();
  await send("One");
  await giveUp();
  expect(chat.state.submissionFailed).toBe(true);
  shown = [];
  await step(() => void chat.editMessage(chat.state.messages[0].id!, "One, reworded"));

  expect(shown.at(-1)).toEqual({ failed: false, questions: 0, returned: "One, reworded" });
  expect(shown.filter(({ questions, returned }) => !questions && !returned)).toEqual([]);
});

it("sends into the conversation that was opened just before", async () => {
  await open({
    status: "completed",
    updated_at: 1,
    messages: [saved(1, "user", "One", null), saved(2, "assistant", "Answer one", 1)],
  });
  await step(() => {
    chat.newSession();
    chat.sendMessage("Fresh");
  });
  await pass(1_000);

  expect(lastStarted().command).toMatchObject({ content: "Fresh", session_id: null });
});

it("still says a message was not sent when trying a failed answer again fails", async () => {
  await open();
  await send("One");
  const socket = await admit("t1", "Half an ans");
  await step(() => {
    socket.receive(failed("t1"));
    socket.receive(event("t1", "done", { status: "failed" }));
  });
  server.session = { id: "s1", session_id: "s1", status: "failed", messages: [], preferences: {} };
  Socket.reachable = false;
  await step(() => void chat.resendLastMessage());
  await giveUp();

  expect(chat.state.submissionFailed).toBe(true);
  expect(chat.state.messages.map((message) => message.content)).toEqual(["One"]);
});

it("sends an unsent message again exactly as it was, with its file and its place", async () => {
  await open({
    status: "completed",
    updated_at: 1,
    messages: [saved(1, "user", "One", null), saved(2, "assistant", "Answer one", 1)],
  });
  await step(() => void chat.sendMessage("Two", [inlinePhoto()]));
  Socket.reachable = false;
  await uploaded(0);
  await giveUp();
  const unsent = chat.state.messages.at(-1)!;
  const request = unsent.requestSnapshot?.submissionRequest;
  expect(request).toMatchObject({
    parent_message_id: 2,
    attachments: [{ type: "upload", upload_id: "up-1" }],
  });
  await comeBack();
  await step(() => void chat.retryFailedSubmission(unsent.id!));
  await pass(10_000);

  expect(started().map(({ command }) => command)).toEqual([expect.objectContaining(request!)]);
  expect(chat.state.messages.map((message) => message.content)).toEqual(["One", "Answer one", "Two", ""]);
});

it.each([7, "7"])("runs a failed question again under the id %j it turns out to be saved under", async (id) => {
  await open();
  await send("One");
  const socket = await admit("t1", "Half an ans");
  await step(() => {
    socket.receive(failed("t1"));
    socket.receive(event("t1", "done", { status: "failed" }));
  });
  expect(chat.state.messages[0].id).toBeLessThan(0);
  server.session = {
    id: "s1", session_id: "s1", status: "failed", preferences: {},
    messages: [{
      ...saved(7, "user", "One", null),
      id,
      metadata: { client_submission_id: lastStarted().command.client_submission_id },
    }],
  };
  await step(() => void chat.resendLastMessage());
  await pass(1_000);

  const again = Socket.all.flatMap((each) => each.commands)
    .filter(({ type }) => type === "regenerate");
  expect(again).toEqual([
    expect.objectContaining({ session_id: "s1", message_id: 7, newest_seen_message_id: 7 }),
  ]);
  expect(chat.state.messages.map(({ content }) => content)).toEqual(["One", ""]);
  expect(chat.state.messages[1].parentMessageId).toBe(7);
});

it("sends the settings chosen for a message, though they are cleared while its file uploads", async () => {
  await open();
  await step(() => {
    chat.setKBs(["calculus"]);
    chat.setPersonaSelection("coach");
    chat.setResourceSelection({ skills: ["proofs"], mcp: [] });
  });
  await step(() => {
    chat.sendMessage("One", [inlinePhoto()]);
    chat.setKBs([]);
    chat.setPersonaSelection("");
    chat.setResourceSelection({ skills: [], mcp: [] });
  });
  expect(started()).toEqual([]);
  await uploaded(0);
  await pass(1_000);

  expect(lastStarted().command).toMatchObject({
    knowledge_bases: ["calculus"],
    persona: "coach",
    skills: ["proofs"],
    attachments: [{ type: "upload", upload_id: "up-1" }],
  });
});

it("shows a turn as stopped when it ends before the server confirms the stop", async () => {
  await open();
  await send("One");
  const socket = await admit("t1", "Answer one");
  await step(() => void chat.cancelStreamingTurn());
  await step(() => socket.receive(done("t1", 1, null)));
  await confirmStop(socket);

  expect(chat.state.isStreaming).toBe(false);
  expect(chat.state.messages.at(-1)?.events?.at(-1)?.metadata).toMatchObject({
    turn_terminal: true,
    status: "cancelled",
  });
});
