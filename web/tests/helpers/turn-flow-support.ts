// MIT-licensed project file (not derived from DeepTutor sources).
// A whole turn without any interface: the real connection and conversation parts over a stand-in
// socket and server.
import assert from "node:assert/strict";



import { AttachmentsRefusedError } from "../../core/turn/attachments";

import { buildVisiblePath } from "../../core/turn/message-branches";

import { createMessageList } from "../../core/turn/messages";

import { buildDeepResearchMerge, researchFollowupStatus } from "../../core/turn/research";

import { readFailedSubmissions } from "../../core/turn/failed-submissions";

import { describeOpenConversation } from "../../core/turn/open-conversation";

import {
  ConversationChangedError,
  type SessionDetail,
  type SessionMessage,
  type SubmissionReplacementReceipt,
} from "../../core/turn/session-message";

import { createTurnFlow, type TurnFlowOptions } from "../../core/turn/turn-flow";

import type { ConversationServer } from "../../core/turn/conversation-server";

import type { TurnNotice, TurnProblem } from "../../core/turn/turn-report";

import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";

import { last, pass, saved, Socket, standInBrowser, type Json } from "../core/stand-ins";


standInBrowser();

/** A page with nothing drawn, in an open conversation whose earlier messages the server has. */
async function page(
  messages: SessionMessage[],
  { server, ...over }: Partial<Omit<TurnFlowOptions, "server">> &
    { server?: Partial<ConversationServer> } = {},
) {
  const session: SessionDetail = {
    id: "s1", session_id: "s1", title: "Limits", created_at: 1, updated_at: 1,
    status: "completed", messages,
  };
  /** What the server says about the conversation. */
  const reads: { answer: ConversationServer["getSession"] } = { answer: async () => session };
  const problems: TurnProblem[] = [];
  const notices: TurnNotice[] = [];
  const flow = createTurnFlow({
    server: {
      getSession: (...request) => reads.answer(...request),
      updateBranchSelection: async () => {},
      getMessageTrace: () => Promise.reject(new Error()),
      replaceSubmission: () => Promise.reject(new Error()),
      supportsSubmissionReplacement: async () => false,
      uploadInlineFiles: async (files) => files,
      updateSessionTitle: async (_, title) => ({ title }),
      deleteMessage: async (_, id) => ({ detachedThreadIds: [], deletedMessageIds: [id] }),
      ...server,
    },
    language: () => "en",
    answerTimeoutMs: () => 180_000,
    onProblem: (problem) => void problems.push(problem),
    onNotice: (notice) => void notices.push(notice),
    ...over,
  });
  const stop = flow.start();
  await flow.reader.read("s1");
  return {
    flow, notices, problems, reads, session, stop,
    get open() { return flow.conversations.get().sessions.s1; },
    async ask(content: string) {
      void flow.send(content);
      await pass(200);
    },
  };
}

/** Another account takes over the page. */
function anotherAccount({ flow }: Awaited<ReturnType<typeof page>>) {
  const stopFollowing = flow.followAccount();
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "other" });
  stopFollowing();
}
/** What the turns that were started asked. */
const asked = () => Socket.all.flatMap(({ commands }) => commands)
  .flatMap(({ type, content }) => type === "start_turn" ? [content] : []);

/** Asked, half answered and stopped; the server took the stop and has more on its way. */
async function stoppedHalfway() {
  const at = await page([saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)]);
  await at.ask("And then?");
  const socket = last();
  socket.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  socket.receive(2, "content", {}, "Then ");
  const stopped = at.flow.stop();
  await pass(0);
  socket.receive(0, "command_ack", {}, "", {
    command_id: socket.commands.at(-1)!.command_id, command_type: "cancel_turn", accepted: true,
  });
  await stopped;
  const [{ client_submission_id }] = socket.commands;
  const question = {
    ...saved(3, "user", "And then?", 2), metadata: { client_submission_id },
  };
  return { at, socket, question };
}

const inline = [{ type: "image", filename: "a.png", base64: "QQ==" }];

/** Something the server has not answered yet. */
function pending<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const refuse = (error_code: string) => last().receive(
  0, "protocol_error", {}, "", { error_code, message: "Refused", retryable: true },
);

/** Start a conversation that the server does not have yet. */
function newConversation({ flow }: Awaited<ReturnType<typeof page>>) {
  const key = flow.startConversation();
  return () => flow.conversations.get().sessions[key];
}

const whyAndSo = () => [saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)];

const cancels = () => Socket.all.flatMap(({ commands }) => commands)
  .filter(({ type }) => type === "cancel_turn");
/** What the server says about a request to stop. */
const confirmStop = (accepted = true) => last().receive(0, "command_ack", {}, "", {
  command_type: "cancel_turn", command_id: cancels().at(-1)!.command_id, accepted,
  ...(accepted ? {} : { error_code: "turn_not_active" }),
});
const stopped = (seq: number) => last().receive(seq, "done", {
  status: "cancelled", user_message_id: 3, assistant_message_id: 4, parent_message_id: null,
});
const askUser = (seq: number) => last().receive(seq, "tool_result", {
  tool_call_id: "c", tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
});
/** The parent of what the turns that were started asked. */
const parents = () => Socket.all.flatMap(({ commands }) => commands)
  .flatMap(({ type, content, parent_message_id }) =>
    type === "start_turn" ? [[content, parent_message_id]] : []);

/** The question was reworded, the new version is being answered, and the student has gone back to
 *  the old one. */
async function backInOldVersion({ isNamed = true, ...over }: Parameters<typeof page>[1] & {
  isNamed?: boolean;
} = {}) {
  const at = await page(whyAndSo(), over);
  const isSent = at.flow.edit(1, "Why really?");
  await pass(1_000);
  if (isNamed) {
    last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
    last().receive(2, "content", {}, "Because");
  }
  at.flow.showVersion(null, 1);
  assert.equal(await isSent, true);
  const inView = () => at.open.messages.at(-1)!.content;
  return { ...at, get open() { return at.open; }, inView };
}

const reportText = "# Filters\n\n## 1. A\n\na\n\n## 2. B\n\nb\n\n## 3. C\n\nc.";
/** A page on which the student confirms the outline of a research. */
async function researchPage() {
  const outline = {
    ...saved(2, "assistant", "1. Poles", 1), capability: "deep_research",
    events: [{
      type: "result", source: "", stage: "", content: "", timestamp: 1, metadata: {
        outline_preview: true, topic: "Filters", sub_topics: [{ title: "Poles", overview: "" }],
      },
    }],
  } as unknown as SessionMessage;
  const at = await page([{ ...saved(1, "user", "Filters", null), capability: "deep_research" }, outline]);
  const list = createMessageList();
  return {
    at,
    async confirm() {
      const requestSnapshot = at.open.messages[0].requestSnapshot!;
      void at.flow.send("Filters", [], { confirmed_outline: [] }, undefined, {
        displayUserMessage: false, persistUserMessage: false,
        requestSnapshotOverride: {
          ...requestSnapshot, content: "Filters", capability: "deep_research",
        },
      });
      await pass(300);
    },
    /** The state of the answer and of the card in it, and that of the card in the old interface. */
    shown() {
      const messages = list(at.open);
      const [, answer] = messages;
      const card = answer.parts.find((part) => part.kind === "research");
      const { messages: path } = buildVisiblePath(at.open.messages, at.open.selectedBranches);
      const report = [...buildDeepResearchMerge(path).followupIndices].at(-1);
      return [messages.length, answer.state, card?.state, answer.text,
        report === undefined ? "editing" : researchFollowupStatus(path[report].events)];
    },
  };
}
const finishReport = (socket: Socket, seq: number, turn_id: string) => {
  socket.receive(seq, "result", { response: reportText }, "", { turn_id });
  socket.receive(seq + 1, "done", {
    status: "completed", user_message_id: null, assistant_message_id: 3, parent_message_id: 2,
  }, "", { turn_id });
};

/** A page whose turn is over just before the network goes, with a message waiting behind it. */
async function pageGoingOffline(server: Partial<ConversationServer> = {}) {
  const at = await page([saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)], {
    server: { supportsSubmissionReplacement: async () => true, ...server },
  });
  await at.ask("And then?");
  const socket = last();
  socket.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  at.flow.add({ content: "Next", send: ["Next"], steerable: false });
  Socket.reachable = false;
  socket.receive(2, "done", {
    status: "completed", user_message_id: 3, assistant_message_id: 4, parent_message_id: 2,
  });
  return at;
}

/** Works out by itself what a question is sent with. */
const ownSettings = (enabled = ["reason"]) => ({
  turnSettings: { readStudentTools: async () => ({ enabled, canSearchWeb: true }) },
});
const started = () => Socket.all.flatMap(({ commands }) => commands)
  .filter(({ type }) => type === "start_turn");

const never = { turnSettings: { readStudentTools: () => new Promise<never>(() => {}) } };
const unsentCopies = () => readFailedSubmissions("s1").map(({ content }) => content);
export { page, anotherAccount, asked, stoppedHalfway, inline, pending, refuse, newConversation, whyAndSo, cancels, confirmStop, stopped, askUser, parents, backInOldVersion, reportText, researchPage, finishReport, pageGoingOffline, ownSettings, started, never, unsentCopies };
