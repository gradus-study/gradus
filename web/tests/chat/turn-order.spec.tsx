// MIT-licensed project file (not derived from DeepTutor sources).
// The order in which one turn's steps take effect: what is sent, over which connection, and what
// the page shows in between. The real chat state and turn client run over a stand-in network,
// because a replaced client hides the commands a connection sends by itself.
import { act, render } from "@testing-library/react";
import { useEffect, useLayoutEffect } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ChatStateAdapterProvider, useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
import { updateRecoveryPrincipal } from "@/lib/recovery-principal";
import {
  SUBMIT_CONNECT_RETRY_INTERVAL_MS,
  SUBMIT_CONNECT_RETRY_LIMIT,
} from "@/lib/send-retry";

initI18n("en");

vi.mock("@/lib/notifications", () => ({ notify: vi.fn() }));

type Json = Record<string, unknown>;
type Chat = ReturnType<typeof useChatStateAdapter>;

class Socket extends EventTarget {
  static all: Socket[] = [];
  static reachable = true;
  readyState = 0;
  commands: Json[] = [];
  constructor() {
    super();
    Socket.all.push(this);
    if (!Socket.reachable) return;
    queueMicrotask(() => this.open());
  }
  open() {
    if (this.readyState !== 0) return;
    this.readyState = 1;
    this.dispatchEvent(new Event("open"));
  }
  send(raw: string) {
    this.commands.push(JSON.parse(raw));
  }
  close() {
    this.readyState = 3;
  }
  /** The network goes away. */
  drop() {
    this.readyState = 3;
    this.dispatchEvent(new Event("close"));
  }
  receive(message: Json) {
    this.dispatchEvent(
      new MessageEvent("message", { data: JSON.stringify({ protocol_version: "8.0", ...message }) }),
    );
  }
}

class Upload {
  static all: Upload[] = [];
  upload = {};
  onload?: () => void;
  onloadend?: () => void;
  status = 0;
  response: unknown = null;
  constructor() {
    Upload.all.push(this);
  }
  open() {}
  setRequestHeader() {}
  send() {}
  abort() {}
}

const server = {
  session: {} as Json,
  refusal: "",
  /** Reading a conversation takes until this. */
  read: Promise.resolve(),
};

function answerRequest(url: string): Response {
  if (url.includes("/submission-replacement")) {
    const detail = { code: server.refusal, message: "", attachments: [] };
    return Response.json({ detail }, { status: 409 });
  }
  if (url.includes("/sessions/capabilities")) {
    return Response.json({ submission_replacement: true });
  }
  if (/\/sessions\/s1(\?|$)/.test(url)) return Response.json(server.session);
  return Response.json({});
}

let chat: Chat;
/** Whether the page saw an answer in progress, each time that changed. */
let answering: boolean[] = [];
let shown: { failed: boolean; questions: number; returned: string | null }[] = [];

function Page() {
  const current = useChatStateAdapter();
  const { isStreaming } = current.state;
  useEffect(() => void answering.push(isStreaming), [isStreaming]);
  useLayoutEffect(() => {
    chat = current;
    shown.push({
      failed: current.state.submissionFailed,
      questions: current.state.messages.filter((message) => message.role === "user").length,
      returned: current.returnedMessage?.content ?? null,
    });
  });
  return null;
}

/** A photo as older pages kept it, which has to be uploaded before the message can go. */
const inlinePhoto = () => ({
  type: "image", filename: "a.png", mime_type: "image/png", base64: btoa("x"),
});
const uploaded = (index: number) =>
  step(() => {
    const upload = Upload.all[index];
    upload.status = 201;
    upload.response = {
      upload_id: `up-${index + 1}`, filename: "a.png", mime_type: "image/png", size_bytes: 1,
      expires_at: 1,
    };
    upload.onload?.();
    upload.onloadend?.();
  });

const step = (work: () => unknown) => act(async () => void (await work()));
const pass = (ms: number) => step(() => vi.advanceTimersByTimeAsync(ms));

/** The page gives up on a server it cannot reach. State settles between tries, as in a browser. */
async function giveUp() {
  for (let tries = 0; tries <= SUBMIT_CONNECT_RETRY_LIMIT; tries += 1) {
    await pass(SUBMIT_CONNECT_RETRY_INTERVAL_MS);
  }
}

/** Send, and leave the connection time to open. */
async function send(...message: Parameters<Chat["sendMessage"]>) {
  await step(() => void chat.sendMessage(...message));
  await pass(SUBMIT_CONNECT_RETRY_INTERVAL_MS);
}

/** The server can be reached again, also by a connection that was still trying. */
async function comeBack() {
  Socket.reachable = true;
  await step(() => Socket.all.at(-1)!.open());
}

const started = () =>
  Socket.all.flatMap((socket) =>
    socket.commands
      .filter((command) => command.type === "start_turn")
      .map((command) => ({ socket, command })),
  );
const lastStarted = () => started().at(-1)!;
const asked = () => started().map(({ command }) => command.content);

let seq = 0;
const event = (turn: string, type: string, metadata: Json = {}, content = "") => ({
  type, source: "chat", stage: "", content, metadata,
  session_id: "s1", turn_id: turn, seq: ++seq, timestamp: seq,
});

/** The server takes the last question on as ``turn`` and begins to answer. */
async function admit(turn: string, text: string) {
  const { socket } = lastStarted();
  seq = 0;
  await step(() => {
    socket.receive(event(turn, "session", { session_id: "s1", turn_id: turn }));
    socket.receive(event(turn, "content", {}, text));
  });
  return socket;
}

const done = (turn: string, question: number, parent: number | null) =>
  event(turn, "done", {
    status: "completed",
    user_message_id: question,
    assistant_message_id: question + 1,
    parent_message_id: parent,
  });

const failed = (turn: string, status = "failed") =>
  event(turn, "error", { turn_terminal: true, status }, "Lost");

/** The server confirms the stop that was asked for over ``socket``. */
const confirmStop = (socket: Socket) =>
  step(() => {
    const { command_id, turn_id } = socket.commands.find(({ type }) => type === "cancel_turn")!;
    socket.receive({
      type: "command_ack", command_type: "cancel_turn", command_id, turn_id, accepted: true,
    });
  });

const saved = (id: number, role: string, content: string, parent: number | null) => ({
  id, session_id: "s1", role, content, events: [], attachments: [], created_at: id,
  parent_message_id: parent,
});

async function open(session?: Json) {
  render(
    <ChatStateAdapterProvider>
      <Page />
    </ChatStateAdapterProvider>,
  );
  if (!session) return step(() => void chat.newSession());
  server.session = { id: "s1", session_id: "s1", title: "", preferences: {}, ...session };
  return step(() => chat.loadSession("s1"));
}

beforeEach(() => {
  vi.useFakeTimers();
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  localStorage.clear();
  sessionStorage.clear();
  Socket.all = [];
  Socket.reachable = true;
  Upload.all = [];
  server.refusal = "attachment_unavailable";
  server.read = Promise.resolve();
  shown = [];
  answering = [];
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("XMLHttpRequest", Upload);
  vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
    if (/\/sessions\/s1(\?|$)/.test(String(input))) await server.read;
    return answerRequest(String(input));
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("sends a waiting message over a connection that outlives the turn before it", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => first.receive(done("t1", 1, null)));
  await pass(1_000);

  expect(lastStarted().command).toMatchObject({ content: "Two", parent_message_id: 2 });
  // The connection of a finished turn is closed only after a while.
  await pass(20_000);
  const second = await admit("t2", "Answer two");
  await step(() => second.receive(done("t2", 3, 2)));

  expect(chat.state.isStreaming).toBe(false);
  expect(chat.state.messages.map((message) => message.content)).toEqual([
    "One", "Answer one", "Two", "Answer two",
  ]);
});

it("sends waiting messages one turn at a time", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => chat.queueMessage("Three", ["Three"], false));
  await step(() => first.receive(done("t1", 1, null)));
  await pass(1_000);
  expect(asked()).toEqual(["One", "Two"]);
  expect(chat.state.queuedMessages.map((message) => message.content)).toEqual(["Three"]);

  const second = await admit("t2", "Answer two");
  await step(() => second.receive(done("t2", 3, 2)));
  await pass(1_000);
  expect(asked()).toEqual(["One", "Two", "Three"]);
});

it("sends waiting messages one turn at a time when their files still have to be uploaded", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two", [inlinePhoto()]], false));
  await step(() => chat.queueMessage("Three", ["Three", [inlinePhoto()]], false));
  await step(() => first.receive(done("t1", 1, null)));
  expect(Upload.all).toHaveLength(1);
  await uploaded(0);
  await pass(1_000);
  expect(asked()).toEqual(["One", "Two"]);

  const second = await admit("t2", "Answer two");
  await step(() => second.receive(done("t2", 3, 2)));
  await uploaded(1);
  await pass(1_000);
  expect(lastStarted().command).toMatchObject({ content: "Three", parent_message_id: 4 });
});

it("lets the page see a turn end when a waiting message follows at once", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  answering = [];
  await step(() => first.receive(done("t1", 1, null)));

  expect(answering).toEqual([false, true]);
});

it("sends an unsent message again before the one waiting behind it", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => chat.queueMessage("Three", ["Three"], false));
  Socket.reachable = false;
  await step(() => first.receive(done("t1", 1, null)));
  await giveUp();
  const unsent = chat.state.messages.at(-1)!;
  expect(unsent).toMatchObject({ content: "Two", failedSubmission: true });
  await comeBack();
  await step(() => void chat.retryFailedSubmission(unsent.id!));
  await pass(10_000);

  expect(asked()).toEqual(["One", "Two"]);
  expect(chat.state.queuedMessages.map((message) => message.content)).toEqual(["Three"]);
});

it.each(["running", "waiting_input"])(
  "asks once for the events of a turn that is %s when its conversation is opened",
  async (status) => {
    await open({
      status,
      updated_at: Date.now() / 1000,
      active_turns: [{ id: "t1", turn_id: "t1" }],
      messages: [saved(1, "user", "One", null)],
    });
    await pass(1_000);

    const replays = Socket.all
      .flatMap((socket) => socket.commands)
      .filter(({ type }) => type === "subscribe_turn" || type === "resume_from");
    expect(replays).toHaveLength(1);
    expect(replays[0]).toMatchObject({ turn_id: "t1" });
  },
);

it("never shows a message as unsent while its refused files send it back", async () => {
  await open();
  await send("One");
  await step(() =>
    lastStarted().socket.receive({
      type: "protocol_error", error_code: "attachment_unavailable", message: "", retryable: false,
      metadata: { attachments: [] },
    }),
  );

  expect(shown.at(-1)).toEqual({ failed: false, questions: 0, returned: "One" });
  expect(shown.filter(({ failed }) => failed)).toEqual([]);
});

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

it.each([0, 10, 1_000])(
  "leaves the next turn alone when the stop of the one before is confirmed %i ms after its end",
  async (delay) => {
    await open();
    await send("One");
    const first = await admit("t1", "Answer one");
    await step(() => chat.queueMessage("Two", ["Two"], false));
    await step(() => chat.queueMessage("Three", ["Three"], false));
    await step(() => void chat.cancelStreamingTurn());
    await step(() => first.receive(done("t1", 1, null)));
    await pass(delay);
    await confirmStop(first);
    await pass(1_000);

    expect(asked()).toEqual(["One", "Two"]);
    const second = await admit("t2", "Answer two");
    expect(chat.state.isStreaming).toBe(true);
    await step(() => second.receive(done("t2", 3, 2)));
    await pass(1_000);
    expect(asked()).toEqual(["One", "Two", "Three"]);
    expect(chat.state.messages.map((message) => message.content)).toEqual([
      "One", "Answer one", "Two", "Answer two", "Three", "",
    ]);
  },
);

it("does not show the next turn as stopped when it is over before the stop is confirmed", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => void chat.cancelStreamingTurn());
  await step(() => first.receive(done("t1", 1, null)));
  await pass(1_000);
  const second = await admit("t2", "Answer two");
  await step(() => second.receive(done("t2", 3, 2)));
  await confirmStop(first);

  expect(chat.state.messages.at(-1)).toMatchObject({ id: 4, content: "Answer two" });
  expect(chat.state.messages.at(-1)?.events?.filter(({ type }) => type === "error")).toEqual([]);
});

it("leaves a turn of another page alone when the stop of the one before is confirmed late", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => void chat.cancelStreamingTurn());
  await step(() => first.receive(done("t1", 1, null)));
  server.session = {
    id: "s1", session_id: "s1", title: "", preferences: {},
    status: "running",
    updated_at: Date.now() / 1000,
    active_turns: [{ id: "t2", turn_id: "t2" }],
    messages: [
      saved(1, "user", "One", null), saved(2, "assistant", "Answer one", 1),
      saved(3, "user", "Two", 2),
    ],
  };
  await step(() => chat.loadSession("s1"));
  expect(chat.state.isStreaming).toBe(true);
  await confirmStop(first);

  expect(chat.state.isStreaming).toBe(true);
});

it.each([false, true])(
  "sends a waiting message only once a failed turn is over (stop asked for: %s)",
  async (stopped) => {
    await open();
    await send("One");
    const first = await admit("t1", "Answer one");
    await step(() => chat.queueMessage("Two", ["Two"], false));
    if (stopped) await step(() => void chat.cancelStreamingTurn());
    await step(() => first.receive(failed("t1", stopped ? "cancelled" : "failed")));
    if (stopped) await confirmStop(first);
    await pass(1_000);
    expect(asked()).toEqual(["One"]);

    await step(() =>
      first.receive(event("t1", "done", {
        status: stopped ? "cancelled" : "failed",
        user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
      })),
    );
    await pass(1_000);
    expect(asked()).toEqual(["One", "Two"]);
    expect(lastStarted().command).toMatchObject({ parent_message_id: 2 });
    const replays = Socket.all.flatMap((socket) => socket.commands)
      .filter(({ type }) => type === "resume_from");
    expect(replays).toEqual([]);
    await admit("t2", "Answer two");
    expect(chat.state.messages.map(({ id, content }) => [id, content])).toEqual([
      [1, "One"], [2, "Answer one"],
      [expect.any(Number), "Two"], [expect.any(Number), "Answer two"],
    ]);
  },
);

it("sends a waiting message only when the server is done with a stopped turn", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);
  expect(chat.state.isStreaming).toBe(false);
  expect(chat.state.messages.at(-1)?.events?.at(-1)?.metadata).toMatchObject({
    status: "cancelled",
  });
  // Until then the server refuses any other turn.
  await pass(2_000);
  expect(asked()).toEqual(["One"]);

  await step(() => {
    first.receive(failed("t1", "cancelled"));
    first.receive(event("t1", "done", {
      status: "cancelled", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
    }));
  });
  await pass(1_000);
  expect(asked()).toEqual(["One", "Two"]);
  expect(lastStarted().command).toMatchObject({ parent_message_id: 2 });
  await admit("t2", "Answer two");
  expect(chat.state.submissionFailed).toBe(false);
  expect(chat.state.messages.map(({ content }) => content)).toEqual([
    "One", "Answer one", "Two", "Answer two",
  ]);
});

it("sends a waiting message when the connection is lost while a turn is being stopped", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);
  await step(() => first.drop());
  await pass(1_000);

  expect(asked()).toEqual(["One", "Two"]);
});

it("sends what the student writes after a stop without waiting for the server", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);
  await send("Two");

  expect(asked()).toEqual(["One", "Two"]);
});

it.each([true, false])(
  "sends a waiting message after a stopped turn that never reports its end (failure shown: %s)",
  async (reported) => {
    await open();
    await send("One");
    const first = await admit("t1", "Answer one");
    await step(() => chat.queueMessage("Two", ["Two"], false));
    await step(() => void chat.cancelStreamingTurn());
    if (reported) await step(() => first.receive(failed("t1", "cancelled")));
    await confirmStop(first);
    await pass(10_000);
    expect(asked()).toEqual(["One"]);
    await pass(10_000);

    expect(asked()).toEqual(["One", "Two"]);
  },
);

it("sends a waiting message when the connection is lost before a failed turn is over", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => first.receive(failed("t1")));
  expect(asked()).toEqual(["One"]);
  await step(() => first.drop());
  await pass(1_000);

  expect(asked()).toEqual(["One", "Two"]);
  // The end of the failed turn still arrives, over its own connection.
  const again = Socket.all.find((socket) =>
    socket.commands.some(({ type, turn_id }) => type === "resume_from" && turn_id === "t1"))!;
  expect(again).not.toBe(lastStarted().socket);
  await step(() =>
    again.receive(event("t1", "done", {
      status: "failed", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
    })),
  );
  await admit("t2", "Answer two");
  expect(chat.state.messages.map(({ id, content }) => [id, content])).toEqual([
    [1, "One"], [2, "Answer one"],
    [expect.any(Number), "Two"], [expect.any(Number), "Answer two"],
  ]);
});

it("marks a waiting message as unsent when the server is gone after a failed turn", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => first.receive(failed("t1")));
  Socket.reachable = false;
  await step(() => first.drop());
  await giveUp();

  expect(chat.state.submissionFailed).toBe(true);
  expect(chat.state.messages.at(-1)).toMatchObject({ content: "Two", failedSubmission: true });
});

it("sends a waiting message when the turn before it was refused", async () => {
  await open({
    status: "completed",
    updated_at: 1,
    messages: [saved(1, "user", "One", null), saved(2, "assistant", "Answer one", 1)],
  });
  await step(() => void chat.regenerateLastMessage());
  await pass(1_000);
  await step(() => chat.queueMessage("Two", ["Two"], false));
  expect(asked()).toEqual([]);
  const socket = Socket.all.find((each) =>
    each.commands.some(({ type }) => type === "regenerate"))!;
  await step(() =>
    socket.receive({
      type: "protocol_error", error_code: "regenerate_busy", message: "Busy", retryable: true,
    }),
  );
  await pass(1_000);

  expect(asked()).toEqual(["Two"]);
});

it("sends an unsent edit again before the message waiting behind it", async () => {
  await open({
    status: "completed",
    updated_at: 1,
    messages: [saved(1, "user", "One", null), saved(2, "assistant", "Answer one", 1)],
  });
  Socket.reachable = false;
  await step(() => void chat.editMessage(1, "One, edited"));
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await giveUp();
  const unsent = chat.state.messages.at(-1)!;
  expect(unsent).toMatchObject({ content: "One, edited", failedSubmission: true });
  await comeBack();
  await step(() => void chat.retryFailedSubmission(unsent.id!));
  await pass(1_000);

  expect(asked()).toEqual(["One, edited"]);
  const socket = await admit("t2", "Answer two");
  await step(() => socket.receive(done("t2", 3, null)));
  await pass(1_000);
  expect(asked()).toEqual(["One, edited", "Two"]);
  expect(lastStarted().command).toMatchObject({ parent_message_id: 4 });
});

it("keeps a message waiting while the reworded one before it is sent back unsent", async () => {
  await open({
    status: "completed",
    updated_at: 1,
    messages: [saved(1, "user", "One", null), saved(2, "assistant", "Answer one", 1)],
  });
  Socket.reachable = false;
  await step(() => void chat.sendMessage("Two"));
  await step(() => chat.queueMessage("Three", ["Three"], false));
  await giveUp();
  await comeBack();
  server.refusal = "conversation_changed";
  await step(() => void chat.editMessage(chat.state.messages.at(-1)!.id!, "Two, reworded"));
  await pass(1_000);

  expect(chat.state.messages.at(-1)).toMatchObject({ content: "Two, reworded", failedSubmission: true });
  expect(asked()).toEqual([]);
});

/** A conversation whose last answer has failed, but whose turn the server has not ended yet. */
async function failedButNotOver() {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Later", ["Later"], false));
  await step(() => first.receive(failed("t1")));
  server.session = {
    id: "s1", session_id: "s1", status: "failed", preferences: {},
    messages: [{
      ...saved(1, "user", "One", null),
      metadata: { client_submission_id: lastStarted().command.client_submission_id },
    }],
  };
  const over = event("t1", "done", {
    status: "failed", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
  });
  return { first, end: () => step(() => first.receive(over)) };
}
const retries = () =>
  Socket.all.flatMap((socket) =>
    socket.commands.filter(({ type }) => type === "regenerate").map(() => socket));

it("keeps a failed answer out of the message the student sends before it is over", async () => {
  const { first, end } = await failedButNotOver();
  await step(() => void chat.sendMessage("Two"));
  await end();
  await pass(400);
  expect(asked()).toEqual(["One", "Two"]);
  expect(lastStarted().socket).not.toBe(first);
  const replays = Socket.all.flatMap((socket) => socket.commands)
    .filter(({ type }) => type === "resume_from");
  expect(replays).toEqual([]);

  const second = await admit("t2", "Answer two");
  expect(chat.state.messages.map(({ id, content }) => [id, content])).toEqual([
    [1, "One"], [2, "Answer one"],
    [expect.any(Number), "Two"], [expect.any(Number), "Answer two"],
  ]);
  await step(() => second.receive(done("t2", 3, 2)));
  await pass(1_000);
  expect(asked()).toEqual(["One", "Two", "Later"]);
});

it("keeps a failed answer out of the retry the student starts before it is over", async () => {
  const { first, end } = await failedButNotOver();
  await step(() => void chat.resendLastMessage());
  await end();
  await pass(400);
  expect(asked()).toEqual(["One"]);
  expect(retries()).toHaveLength(1);
  const [socket] = retries();
  expect(socket).not.toBe(first);

  seq = 0;
  await step(() => {
    socket.receive(event("t2", "session", { session_id: "s1", turn_id: "t2" }));
    socket.receive(event("t2", "content", {}, "Better answer"));
  });
  expect(chat.state.messages.map(({ content }) => content)).toEqual(["One", "Better answer"]);
  await step(() => socket.receive(done("t2", 1, null)));
  await pass(1_000);
  expect(chat.state.messages.slice(0, 2).map(({ id }) => id)).toEqual([1, 2]);
  expect(asked()).toEqual(["One", "Later"]);
});

it("does not lose a retry when the failed turn ends while the server is asked about it", async () => {
  const { end } = await failedButNotOver();
  let answer = () => {};
  server.read = new Promise((resolve) => void (answer = resolve));
  await step(() => void chat.resendLastMessage());
  await end();
  await pass(1_000);
  expect(asked()).toEqual(["One"]);
  await step(() => answer());
  await pass(1_000);

  expect(retries()).toHaveLength(1);
  expect(asked()).toEqual(["One"]);
});

it("sends a waiting message when the server cannot be asked about a retry", async () => {
  const { end } = await failedButNotOver();
  let refuse = (_: Error) => {};
  server.read = new Promise((_, reject) => void (refuse = reject));
  await step(() => void chat.resendLastMessage());
  await end();
  await step(() => refuse(new Error("offline")));
  await pass(1_000);

  expect(retries()).toEqual([]);
  expect(asked()).toEqual(["One", "Later"]);
});

it.each([false, true])(
  "answers a stopped question again though its turn ends meanwhile (a message waiting: %s)",
  async (waiting) => {
    await open();
    await send("One");
    const first = await admit("t1", "Answer one");
    if (waiting) await step(() => chat.queueMessage("Later", ["Later"], false));
    await step(() => void chat.cancelStreamingTurn());
    await confirmStop(first);
    server.session = {
      id: "s1", session_id: "s1", status: "cancelled", preferences: {},
      messages: [{
        ...saved(1, "user", "One", null),
        metadata: { client_submission_id: lastStarted().command.client_submission_id },
      }],
    };
    let answer = () => {};
    server.read = new Promise((resolve) => void (answer = resolve));
    await step(() => void chat.regenerateLastMessage());
    await step(() =>
      first.receive(event("t1", "done", {
        status: "cancelled", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
      })),
    );
    await step(() => answer());
    await pass(1_000);

    expect(retries()).toHaveLength(1);
    const [socket] = retries();
    expect(socket.commands.find(({ type }) => type === "regenerate"))
      .toMatchObject({ message_id: 2, newest_seen_message_id: 2 });
    expect(chat.state.messages.map(({ content, parentMessageId }) => [content, parentMessageId]))
      .toEqual([["One", null], ["", 1]]);
    seq = 0;
    await step(() => {
      socket.receive(event("t2", "session", { session_id: "s1", turn_id: "t2" }));
      socket.receive(event("t2", "content", {}, "Better answer"));
      socket.receive(event("t2", "done", {
        status: "completed", user_message_id: 1, assistant_message_id: 3, parent_message_id: null,
      }));
    });
    await pass(1_000);

    expect(chat.state.messages.slice(0, 2).map(({ id, content }) => [id, content])).toEqual([
      [1, "One"], [3, "Better answer"],
    ]);
    expect(asked()).toEqual(waiting ? ["One", "Later"] : ["One"]);
    if (waiting) expect(lastStarted().command).toMatchObject({ parent_message_id: 3 });
  },
);

it.each([
  ["cannot be read", null],
  ["does not have the question yet", []],
  ["names it by a string", [{ ...saved(1, "user", "B", null), id: "1" }]],
])("answers a card's answer again though its turn ends while the server %s", async (_, messages) => {
  await open();
  await send("B", undefined, undefined, undefined, { masteryAnswer: { question_id: "q", text: "B" } });
  expect(lastStarted().command.client_submission_id).toBeUndefined();
  const first = await admit("t1", "Right");
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);
  server.session = { id: "s1", session_id: "s1", status: "cancelled", preferences: {}, messages };
  let answer = () => {};
  server.read = new Promise((resolve, reject) => {
    answer = () => (messages ? resolve() : reject(new Error("offline")));
  });
  await step(() => void chat.regenerateLastMessage());
  await step(() =>
    first.receive(event("t1", "done", {
      status: "cancelled", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
    })),
  );
  await step(() => answer());
  await pass(1_000);

  expect(retries()).toHaveLength(1);
  expect(retries()[0].commands.find(({ type }) => type === "regenerate"))
    .toMatchObject({ message_id: 2 });
});

it("does not answer a turn of another page again when it appears while the server is asked", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);
  let answer = () => {};
  server.read = new Promise((resolve) => void (answer = resolve));
  await step(() => void chat.regenerateLastMessage());
  server.read = Promise.resolve();
  server.session = {
    id: "s1", session_id: "s1", status: "completed", preferences: {},
    messages: [
      {
        ...saved(1, "user", "One", null),
        metadata: { client_submission_id: lastStarted().command.client_submission_id },
      },
      saved(2, "assistant", "Answer one", 1),
      saved(3, "user", "Elsewhere", 2), saved(4, "assistant", "Answer elsewhere", 3),
    ],
  };
  await step(() => chat.loadSession("s1", { revalidate: true }));
  await step(() => answer());
  await pass(1_000);

  expect(retries()).toEqual([]);
  expect(chat.state.isStreaming).toBe(false);
  expect(chat.state.messages.map(({ content }) => content)).toEqual([
    "One", "Answer one", "Elsewhere", "Answer elsewhere",
  ]);
});
