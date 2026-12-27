// MIT-licensed project file (not derived from DeepTutor sources).
// What the page does with the connection of a turn: what it sends over it, when it opens, asks
// again, gives up and closes, and what it tells the learner. The real chat state and turn client run
// over a stand-in network.
import { act, render } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ChatStateAdapterProvider, useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import { currentUrl } from "@/features/chat/controllers/uploads";
import { initI18n } from "@/i18n/init";
import { notify } from "@/lib/notifications";
import { updateRecoveryPrincipal } from "@/lib/recovery-principal";

initI18n("zh");

vi.mock("@/lib/notifications", () => ({ notify: vi.fn() }));

const LOST = "生成过程中连接已断开，请重新发送消息。";
const UNREACHABLE = "无法连接到服务器，请检查网络后重试。";

type Json = Record<string, unknown>;

class Socket extends EventTarget {
  static all: Socket[] = [];
  /** What a new connection meets: a server, silence, or a refusal. */
  static network: "up" | "silent" | "down" = "up";
  readyState = 0;
  commands: Json[] = [];
  constructor() {
    super();
    Socket.all.push(this);
    const { network } = Socket;
    if (network === "silent") return;
    queueMicrotask(() => {
      if (network === "down") return this.drop();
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
  drop() {
    this.readyState = 3;
    this.dispatchEvent(new Event("close"));
  }
  receive(message: Json) {
    this.dispatchEvent(
      new MessageEvent("message", { data: JSON.stringify({ protocol_version: "8.0", ...message }) }),
    );
  }
  sent(type: string) {
    return this.commands.filter((command) => command.type === type);
  }
}

let chat: ReturnType<typeof useChatStateAdapter>;
let reads = 0;
let session: Json;
/** Reading a conversation takes until this. */
let read = Promise.resolve();
let unmount: () => void;

function Page() {
  const current = useChatStateAdapter();
  useLayoutEffect(() => void (chat = current));
  return null;
}

const step = (work: () => unknown) => act(async () => void (await work()));
const pass = (ms: number) => step(() => vi.advanceTimersByTimeAsync(ms));
const last = () => Socket.all.at(-1)!;
const answer = () => chat.state.messages.at(-1)!;
const said = () => vi.mocked(notify).mock.calls;
const error = (durationMs: number) => ({ tone: "error", durationMs });

async function renderPage() {
  ({ unmount } = render(
    <ChatStateAdapterProvider>
      <Page />
    </ChatStateAdapterProvider>,
  ));
  await step(() => void chat.newSession());
}

const event = (seq: number, type: string, metadata: Json = {}, content = "") => ({
  type, source: "chat", stage: "", content, metadata,
  session_id: "s1", turn_id: "t1", seq, timestamp: seq,
});
const ids = { user_message_id: 1, assistant_message_id: 2, parent_message_id: null };

async function ask() {
  await step(() => void chat.sendMessage("Why?"));
  await pass(200);
}
/** Ask, and get the beginning of an answer. */
async function beginAnswer() {
  await ask();
  await step(() => {
    last().receive(event(1, "session", { session_id: "s1", turn_id: "t1" }));
    last().receive(event(2, "content", {}, "Because"));
  });
  return last();
}

beforeEach(async () => {
  vi.useFakeTimers();
  vi.spyOn(console, "error").mockImplementation(() => {});
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  localStorage.clear();
  sessionStorage.clear();
  Socket.all = [];
  Socket.network = "up";
  reads = 0;
  read = Promise.resolve();
  session = { id: "s1", session_id: "s1", title: "", preferences: {}, messages: [] };
  vi.mocked(notify).mockClear();
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
    if (!/\/sessions\/s1(\?|$)/.test(String(input))) return Response.json({});
    reads += 1;
    await read;
    return Response.json(session);
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("goes on with an answer where the connection was lost", async () => {
  await renderPage();
  const first = await beginAnswer();
  await step(() => first.drop());
  await pass(1_000);

  expect(last()).not.toBe(first);
  expect(last().sent("start_turn")).toEqual([]);
  expect(last().sent("resume_from")).toMatchObject([{ turn_id: "t1", seq: 2 }]);
  await step(() => {
    last().receive(event(3, "content", {}, " of this."));
    last().receive(event(4, "done", { status: "completed", ...ids }));
  });
  expect([chat.state.isStreaming, answer().content]).toEqual([false, "Because of this."]);
  expect(said()).toEqual([]);
});

it("asks again when a running turn has been silent for as long as the settings allow", async () => {
  await renderPage();
  const socket = await beginAnswer();
  await pass(170_000);
  const before = socket.sent("resume_from").length;
  await pass(30_000);
  expect(socket.sent("resume_from").length).toBe(before + 1);
  // Not on every look: it has just asked.
  await pass(60_000);
  expect(socket.sent("resume_from").length).toBe(before + 1);
  expect(chat.state.isStreaming).toBe(true);
});

it("does not ask again while the turn waits for the student", async () => {
  await renderPage();
  const socket = await beginAnswer();
  await step(() => socket.receive(event(3, "tool_result", {
    tool_call_id: "c", tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
  })));
  await pass(10_000);
  const before = socket.sent("resume_from").length;
  await pass(400_000);
  expect(socket.sent("resume_from").length).toBe(before);
});

it("keeps the connection of a finished turn a while, for the title that comes after it", async () => {
  await renderPage();
  const socket = await beginAnswer();
  await step(() => socket.receive(event(3, "done", { status: "completed", ...ids })));
  const token = chat.sidebarRefreshToken;
  await pass(4_900);
  expect(chat.sidebarRefreshToken).toBe(token);
  await pass(200);
  expect(chat.sidebarRefreshToken).toBe(token + 1);
  await pass(14_900);
  await step(() => socket.receive(event(4, "session_meta", { title: "Causes" })));
  expect(chat.state.sessionTitle).toBe("Causes");
  await pass(4_900);
  expect(socket.readyState).toBe(1);
  await pass(200);
  expect(socket.readyState).toBe(3);
});

it("reads the conversation when a finished turn does not say what it saved", async () => {
  await renderPage();
  const socket = await beginAnswer();
  await step(() => socket.receive(event(3, "done", { status: "completed" })));
  await pass(0);
  expect(reads).toBe(1);
});

it("does not read it when the turn failed", async () => {
  await renderPage();
  const socket = await beginAnswer();
  await step(() => socket.receive(event(3, "done", { status: "failed" })));
  await pass(0);
  expect(reads).toBe(0);
});

it("says so when it gives up connecting", async () => {
  await renderPage();
  await ask();
  Socket.network = "down";
  await step(() => last().drop());
  await pass(20_000);

  expect(chat.state.isStreaming).toBe(false);
  expect(said()).toEqual([[LOST, error(6_000)]]);
  expect(answer().events?.at(-1)).toMatchObject({
    type: "error", content: LOST, metadata: { status: "failed", turn_terminal: true },
  });
});

it.each(["silent", "down"] as const)("marks a message as unsent when the network is %s", async (network) => {
  await renderPage();
  Socket.network = network;
  await ask();
  await pass(11_000);
  expect(chat.state.isStreaming).toBe(true);
  await pass(2_000);

  expect(answer()).toMatchObject({ content: "Why?", failedSubmission: true });
  expect(said()).toEqual([[UNREACHABLE, error(6_000)]]);
});

it("puts the reason into an answer that could not be asked for again", async () => {
  await renderPage();
  const socket = await beginAnswer();
  await step(() => socket.receive(event(3, "done", { status: "completed", ...ids })));
  Socket.network = "silent";
  await step(() => void chat.regenerateLastMessage());
  await pass(13_000);

  expect(chat.state.isStreaming).toBe(false);
  expect(answer().events?.at(-1)).toMatchObject({ type: "error", content: UNREACHABLE });
  expect(said()).toEqual([[UNREACHABLE, error(6_000)]]);
});

it("hands over the files of a message once the server has taken it", async () => {
  await renderPage();
  // The file as this page uploaded it, before any conversation holds it.
  const unsent = "/files/uploads/up-1/content";
  const file = { type: "file", filename: "a.pdf", id: "up-1", upload: true };
  await step(() => void chat.sendMessage("Why?", [file]));
  await pass(200);
  expect(currentUrl(unsent)).toBe(unsent);
  await step(() => last().receive(event(1, "session", { session_id: "s1", turn_id: "t1" })));
  // From now on the page fetches it from the conversation that took it.
  expect(currentUrl(unsent)).toBe("/files/attachments/s1/up-1/a.pdf");
});

it("says so when the copy of an unsent message cannot follow into its conversation", async () => {
  await renderPage();
  await ask();
  localStorage.clear();
  sessionStorage.clear();
  await step(() => last().receive(event(1, "session", { session_id: "s1", turn_id: "t1" })));

  expect(said()).toEqual([[expect.stringMatching(/^部分未发送的消息无法转入/), error(10_000)]]);
  expect(chat.state.sessionId).toBe("s1");
});

it("keeps nothing of an account that is no longer signed in", async () => {
  await renderPage();
  const socket = await beginAnswer();
  await step(() => updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "u2" }));
  expect(socket.readyState).toBe(3);
  await step(() => socket.receive(event(3, "content", {}, " of")));

  expect(chat.state).toMatchObject({ messages: [], isStreaming: false });
  await pass(400_000);
  expect(Socket.all).toHaveLength(1);
});

it("closes its connections when the page goes", async () => {
  await renderPage();
  const socket = await beginAnswer();
  await step(unmount);
  expect(socket.readyState).toBe(3);
  await pass(400_000);
  expect(Socket.all).toHaveLength(1);
});

const sent = (type: string) => Socket.all.flatMap((socket) => socket.sent(type));
const acknowledge = (accepted = true) =>
  step(() => {
    const [command] = last().commands.slice(-1);
    last().receive({
      type: "command_ack", command_type: command.type, command_id: command.command_id,
      turn_id: "t1", accepted,
    });
  });
const signIn = async (user: string) => {
  await step(() => updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: user }));
};

it("offers a waiting message to the turn that runs, and takes it back when withdrawn", async () => {
  await renderPage();
  await beginAnswer();
  await step(() => chat.queueMessage("Shorter", ["Shorter"], true));
  const { id } = chat.state.queuedMessages[0];
  expect(sent("user_input")).toMatchObject([
    { turn_id: "t1", content: "Shorter", command_id: id },
  ]);
  await step(() => chat.withdrawQueuedMessage(id));

  expect(chat.state.queuedMessages).toEqual([]);
  expect(sent("user_input")[1]).toMatchObject({ turn_id: "t1", content: "", withdraw: id });
});

it("goes on with the turn when the server does not take the stop", async () => {
  await renderPage();
  await beginAnswer();
  await step(() => void chat.cancelStreamingTurn());
  await acknowledge(false);

  expect(chat.state.isStreaming).toBe(true);
  expect(said()).toEqual([[UNREACHABLE, { tone: "error" }]]);
});

it("keeps a message as unsent when it is stopped before the server has taken it", async () => {
  await renderPage();
  await ask();
  const socket = last();
  await step(() => void chat.cancelStreamingTurn());

  expect(answer()).toMatchObject({ content: "Why?", failedSubmission: true });
  expect(socket.readyState).toBe(3);
  expect(sent("cancel_turn")).toEqual([]);
});

it("repeats an unconfirmed reply to the tutor under the same id", async () => {
  await renderPage();
  const socket = await beginAnswer();
  await step(() => socket.receive(event(3, "tool_result", {
    tool_call_id: "c", tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
  })));
  const replies: unknown[] = [];
  const reply = (text: string) => step(() => void chat
    .submitUserReply({ text, answers: [{ questionId: "q", text }] })
    .then((taken) => replies.push(taken), (error: Error) => replies.push(error.message)));
  await reply("A");
  await pass(31_000);
  await reply("A");
  await acknowledge();
  await reply("B");
  await acknowledge(false);

  const [first, again, other] = sent("submit_user_reply");
  expect(first).toMatchObject({ turn_id: "t1", text: "A", answers: [{ questionId: "q", text: "A" }] });
  expect(again.command_id).toBe(first.command_id);
  expect(other.command_id).not.toBe(first.command_id);
  expect(replies).toEqual(["command_delivery_unconfirmed", true, false]);
});

it("does not reply when no turn waits for it", async () => {
  await renderPage();
  const socket = await beginAnswer();
  await step(() => socket.receive(event(3, "done", { status: "completed", ...ids })));
  await expect(chat.submitUserReply("A")).resolves.toBe(false);
  expect(sent("submit_user_reply")).toEqual([]);
});

it("sends nothing when a file of the message cannot be uploaded", async () => {
  await renderPage();
  const damaged = { type: "file", filename: "a.pdf", base64: "%" };
  let taken: unknown;
  await step(async () => void (taken = await chat.sendMessage("Why?", [damaged])));

  expect(taken).toBe(false);
  expect(chat.state.messages).toEqual([]);
  expect(said()).toEqual([["这条消息的文件没有传上去，请稍后再试。", error(10_000)]]);
});

/** Ask, and let the answer fail with the question saved. */
async function failAnswer() {
  const socket = await beginAnswer();
  await step(() => socket.receive(event(3, "done", { status: "failed", ...ids })));
  session.status = "failed";
  session.messages = [
    {
      id: 1, role: "user", content: "Why?", parent_message_id: null,
      metadata: { request_snapshot: { content: "Why?" } },
    },
    { id: 2, role: "assistant", content: "Because", parent_message_id: 1 },
  ];
}

it("says so when the server cannot be asked about a failed question", async () => {
  await renderPage();
  await failAnswer();
  read = Promise.reject(new Error("offline"));
  await step(() => void chat.resendLastMessage());

  expect(said()).toEqual([[UNREACHABLE, { tone: "error" }]]);
  expect(sent("regenerate")).toEqual([]);
  expect(answer().content).toBe("Because");
});

it("does not tell another account that a stop could not be confirmed", async () => {
  await renderPage();
  await signIn("a");
  await step(() => void chat.newSession());
  await beginAnswer();
  await step(() => void chat.cancelStreamingTurn());
  await signIn("b");

  expect(said()).toEqual([]);
});

it.each(["page is gone", "account has changed"])(
  "does not run a failed question again when the %s before the server has answered",
  async (what) => {
    await renderPage();
    await signIn("a");
    await step(() => void chat.newSession());
    await failAnswer();
    const before = Socket.all.length;
    let answerRead = () => {};
    read = new Promise((resolve) => void (answerRead = resolve));
    await step(() => void chat.resendLastMessage());
    if (what === "page is gone") {
      await step(unmount);
    } else {
      await signIn("b");
      // The same conversation number in the other account, also with a failed answer.
      read = Promise.resolve();
      await step(() => void chat.loadSession("s1"));
    }
    await step(() => answerRead());
    await pass(1_000);

    expect(Socket.all).toHaveLength(before);
    expect(sent("regenerate")).toEqual([]);
  },
);

it("closes the connection of a finished turn at once when the account changes", async () => {
  await renderPage();
  await signIn("a");
  await step(() => void chat.newSession());
  const socket = await beginAnswer();
  await step(() => socket.receive(event(3, "done", { status: "completed", ...ids })));
  expect(socket.readyState).toBe(1);
  await signIn("b");

  expect(socket.readyState).toBe(3);
  await pass(60_000);
  expect(Socket.all).toHaveLength(1);
});

it("does not leave an error unhandled when the page goes before an offer is confirmed", async () => {
  await renderPage();
  const unhandled = vi.fn();
  process.on("unhandledRejection", unhandled);
  await beginAnswer();
  await step(() => chat.queueMessage("Shorter", ["Shorter"], true));
  await step(unmount);
  vi.useRealTimers();
  await new Promise((resolve) => setTimeout(resolve, 10));
  process.off("unhandledRejection", unhandled);

  expect(unhandled).not.toHaveBeenCalled();
});
