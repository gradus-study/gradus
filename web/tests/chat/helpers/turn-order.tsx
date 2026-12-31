// MIT-licensed project file (not derived from DeepTutor sources).
// The order in which one turn's steps take effect: what is sent, over which connection, and what
// the page shows in between. The real chat state and turn client run over a stand-in network,
// because a replaced client hides the commands a connection sends by itself.
import { act, render } from "@testing-library/react";
import { useEffect, useLayoutEffect } from "react";
import { vi } from "vitest";

import { ChatStateAdapterProvider, useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import {
  SUBMIT_CONNECT_RETRY_INTERVAL_MS,
  SUBMIT_CONNECT_RETRY_LIMIT,
} from "@/core/turn/send-retry";

initI18n("en");

export type Json = Record<string, unknown>;
export type Chat = ReturnType<typeof useChatStateAdapter>;

export class Socket extends EventTarget {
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
      new MessageEvent("message", { data: JSON.stringify({ protocol_version: "9.0", ...message }) }),
    );
  }
}

export class Upload {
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

export const server = {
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

export let chat: Chat;
/** Whether the page saw an answer in progress, each time that changed. */
export let answering: boolean[] = [];
export let shown: { failed: boolean; questions: number; returned: string | null }[] = [];
let readShown = () => shown;
let readAnswering = () => answering;

export function observeAnswering(read: () => typeof answering) {
  readAnswering = read;
}

export function observeShown(read: () => typeof shown) {
  readShown = read;
}

export function Page() {
  const current = useChatStateAdapter();
  const { isStreaming } = current.state;
  useEffect(() => void readAnswering().push(isStreaming), [isStreaming]);
  useLayoutEffect(() => {
    chat = current;
    readShown().push({
      failed: current.state.submissionFailed,
      questions: current.state.messages.filter((message) => message.role === "user").length,
      returned: current.returnedMessage?.content ?? null,
    });
  });
  return null;
}

/** A photo as older pages kept it, which has to be uploaded before the message can go. */
export const inlinePhoto = () => ({
  type: "image", filename: "a.png", mime_type: "image/png", base64: btoa("x"),
});
export const uploaded = (index: number) =>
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

export const step = (work: () => unknown) => act(async () => void (await work()));
export const pass = (ms: number) => step(() => vi.advanceTimersByTimeAsync(ms));

/** The page gives up on a server it cannot reach. State settles between tries, as in a browser. */
export async function giveUp() {
  for (let tries = 0; tries <= SUBMIT_CONNECT_RETRY_LIMIT; tries += 1) {
    await pass(SUBMIT_CONNECT_RETRY_INTERVAL_MS);
  }
}

/** Send, and leave the connection time to open. */
export async function send(...message: Parameters<Chat["sendMessage"]>) {
  await step(() => void chat.sendMessage(...message));
  await pass(SUBMIT_CONNECT_RETRY_INTERVAL_MS);
}

/** The server can be reached again, also by a connection that was still trying. */
export async function comeBack() {
  Socket.reachable = true;
  await step(() => Socket.all.at(-1)!.open());
}

export const started = () =>
  Socket.all.flatMap((socket) =>
    socket.commands
      .filter((command) => command.type === "start_turn")
      .map((command) => ({ socket, command })),
  );
export const lastStarted = () => started().at(-1)!;
export const asked = () => started().map(({ command }) => command.content);

let seq = 0;
let readSequence = () => seq;
let writeSequence = (value: number) => { seq = value; };

export function observeSequence(read: () => number, write: (value: number) => void) {
  readSequence = read;
  writeSequence = write;
}

export const event = (turn: string, type: string, metadata: Json = {}, content = "") => {
  writeSequence(readSequence() + 1);
  return {
    type, source: "chat", stage: "", content, metadata,
    session_id: "s1", turn_id: turn, seq: readSequence(), timestamp: readSequence(),
  };
};

/** The server takes the last question on as ``turn`` and begins to answer. */
export async function admit(turn: string, text: string) {
  const { socket } = lastStarted();
  writeSequence(0);
  await step(() => {
    socket.receive(event(turn, "session", { session_id: "s1", turn_id: turn }));
    socket.receive(event(turn, "content", {}, text));
  });
  return socket;
}

export const done = (turn: string, question: number, parent: number | null) =>
  event(turn, "done", {
    status: "completed",
    user_message_id: question,
    assistant_message_id: question + 1,
    parent_message_id: parent,
  });

export const failed = (turn: string, status = "failed") =>
  event(turn, "error", { turn_terminal: true, status }, "Lost");

/** The server confirms the stop that was asked for over ``socket``. */
export const confirmStop = (socket: Socket) =>
  step(() => {
    const { command_id, turn_id } = socket.commands.find(({ type }) => type === "cancel_turn")!;
    socket.receive({
      type: "command_ack", command_type: "cancel_turn", command_id, turn_id, accepted: true,
    });
  });

export const saved = (id: number, role: string, content: string, parent: number | null) => ({
  id, session_id: "s1", role, content, events: [], attachments: [], created_at: id,
  parent_message_id: parent,
});

export async function open(session?: Json) {
  render(
    <ChatStateAdapterProvider>
      <Page />
    </ChatStateAdapterProvider>,
  );
  if (!session) return step(() => void chat.newSession());
  server.session = { id: "s1", session_id: "s1", title: "", preferences: {}, ...session };
  return step(() => chat.loadSession("s1"));
}

/** A conversation whose last answer has failed, but whose turn the server has not ended yet. */
export async function failedButNotOver() {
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

export const retries = () =>
  Socket.all.flatMap((socket) =>
    socket.commands.filter(({ type }) => type === "regenerate").map(() => socket));

export function setupTurnOrder() {
  vi.useFakeTimers();
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  localStorage.clear();
  sessionStorage.clear();
  Socket.all = [];
  Socket.reachable = true;
  Upload.all = [];
  server.session = {};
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
}

export function cleanupTurnOrder() {
  vi.useRealTimers();
  vi.unstubAllGlobals();
}
