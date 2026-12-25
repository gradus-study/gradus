// MIT-licensed project file (not derived from DeepTutor sources).
// The order in which one turn's steps take effect: what is sent, over which connection, and what
// the page shows in between. The real chat state and turn client run over a stand-in network,
// because a replaced client hides the commands a connection sends by itself.
import { act, render } from "@testing-library/react";
import { useLayoutEffect } from "react";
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
    queueMicrotask(() => {
      if (this.readyState !== 0) return;
      this.readyState = 1;
      this.dispatchEvent(new Event("open"));
    });
  }
  send(raw: string) {
    this.commands.push(JSON.parse(raw));
  }
  close() {
    this.readyState = 3;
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

const server = { session: {} as Json };

function answerRequest(url: string): Response {
  if (url.includes("/submission-replacement")) {
    const detail = { code: "attachment_unavailable", message: "", attachments: [] };
    return Response.json({ detail }, { status: 409 });
  }
  if (url.includes("/sessions/capabilities")) {
    return Response.json({ submission_replacement: true });
  }
  if (/\/sessions\/s1(\?|$)/.test(url)) return Response.json(server.session);
  return Response.json({});
}

let chat: Chat;
let shown: { failed: boolean; questions: number; returned: string | null }[] = [];

function Page() {
  const current = useChatStateAdapter();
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

const started = () =>
  Socket.all.flatMap((socket) =>
    socket.commands
      .filter((command) => command.type === "start_turn")
      .map((command) => ({ socket, command })),
  );
const lastStarted = () => started().at(-1)!;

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
  shown = [];
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("XMLHttpRequest", Upload);
  vi.stubGlobal("fetch", async (input: RequestInfo | URL) => answerRequest(String(input)));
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
  const contents = () => started().map(({ command }) => command.content);

  await step(() => first.receive(done("t1", 1, null)));
  await pass(1_000);
  expect(contents()).toEqual(["One", "Two"]);
  expect(chat.state.queuedMessages.map((message) => message.content)).toEqual(["Three"]);

  const second = await admit("t2", "Answer two");
  await step(() => second.receive(done("t2", 3, 2)));
  await pass(1_000);
  expect(contents()).toEqual(["One", "Two", "Three"]);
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

// Expected to fail: the send still reads the conversation that was open before, and the message
// goes there. State that changes at once puts it into the new one; then remove ``fails``.
it.fails("sends into the conversation that was opened just before", async () => {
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

// Expected to fail: when the page gives up, the retry still reads the state from before, takes the
// message for sent and puts the old answer back, which hides that it was not. State that changes at
// once keeps the notice; then remove ``fails``.
it.fails("still says a message was not sent when trying a failed answer again fails", async () => {
  await open();
  await send("One");
  const socket = await admit("t1", "Half an ans");
  await step(() => {
    socket.receive(event("t1", "error", { turn_terminal: true, status: "failed" }, "Lost"));
    socket.receive(event("t1", "done", { status: "failed" }));
  });
  server.session = { id: "s1", session_id: "s1", status: "failed", messages: [], preferences: {} };
  Socket.reachable = false;
  await step(() => void chat.resendLastMessage());
  await giveUp();

  expect(chat.state.submissionFailed).toBe(true);
  expect(chat.state.messages.map((message) => message.content)).toEqual(["One"]);
});

it("sends the settings chosen for a message, though they are cleared while its file uploads", async () => {
  await open();
  await step(() => {
    chat.setKBs(["calculus"]);
    chat.setPersonaSelection("coach");
    chat.setResourceSelection({ skills: ["proofs"], mcp: [] });
  });
  await step(() => {
    chat.sendMessage("One", [
      { type: "image", filename: "a.png", mime_type: "image/png", base64: btoa("x") },
    ]);
    chat.setKBs([]);
    chat.setPersonaSelection("");
    chat.setResourceSelection({ skills: [], mcp: [] });
  });
  expect(started()).toEqual([]);
  await step(() => {
    const [upload] = Upload.all;
    upload.status = 201;
    upload.response = {
      upload_id: "up-1", filename: "a.png", mime_type: "image/png", size_bytes: 1, expires_at: 1,
    };
    upload.onload?.();
    upload.onloadend?.();
  });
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
  const cancel = socket.commands.find(({ type }) => type === "cancel_turn")!;
  await step(() => socket.receive(done("t1", 1, null)));
  await step(() =>
    socket.receive({
      type: "command_ack", command_type: "cancel_turn", command_id: cancel.command_id,
      accepted: true, turn_id: "t1",
    }),
  );

  expect(chat.state.isStreaming).toBe(false);
  expect(chat.state.messages.at(-1)?.events?.at(-1)?.metadata).toMatchObject({
    turn_terminal: true,
    status: "cancelled",
  });
});
