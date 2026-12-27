// MIT-licensed project file (not derived from DeepTutor sources).
// What a student can do in the open conversation. Each of it is also tried in one that is not open
// any more, and with a server that refuses it.
import assert from "node:assert/strict";



import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";

import { ApiError } from "../../core/http/errors";

import { isAskUserAnswer } from "../../core/turn/ask-user-state";

import type { TutorQuestion } from "../../core/turn/messages";

import type {
  MessageTracePage, SessionDetail, SessionMessage,
} from "../../core/turn/session-message";

import type { Taken } from "../../core/turn/conversation";

import {
  commands, detail, page, phase, talk, texts, twoVersions, type Conversation,
} from "../core/chat-page";

import { last, pass, saved, Socket, standInBrowser, type Json } from "../core/stand-ins";


standInBrowser();

const nothing = { text: false, files: false };
const all = { text: true, files: true };
const file = { type: "file", id: "f1", filename: "notes.pdf", upload: true };
/** A page with a conversation open. */
async function open(id = "s1", over: Parameters<typeof page>[0] = {}, rows: Json = {}) {
  const at = page(over);
  Object.assign(at.rows, rows);
  const conversation = at.chat.open(id);
  await pass(0);
  return { ...at, at: conversation };
}
const started = () => commands("start_turn").map(({ content }) => content);
const named = (seq = 1, turn_id = "t1") =>
  last().receive(seq, "session", { session_id: "s1", turn_id }, "", { turn_id });
const done = (seq: number, question = 3, over: Json = {}) => last().receive(seq, "done", {
  status: "completed", user_message_id: question, assistant_message_id: question + 1,
  parent_message_id: question - 1, ...over,
});
const refuse = (error_code = "start_turn_rejected", metadata: Json = {}) => last().receive(
  0, "protocol_error", metadata, "", { error_code, message: "Not now.", retryable: true });
const acknowledge = (type: string, accepted = true) => last().receive(0, "command_ack", {}, "", {
  command_type: type, command_id: commands(type).at(-1)!.command_id, accepted,
  ...(accepted ? {} : { error_code: "turn_not_active" }),
});
const down = () => Promise.reject(new Error("down"));
const refusal = { code: "refused", message: "Not now." } as const;
const asksBack = {
  tool_call_id: "c", tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
};
const asksTutor = (seq: number) => last().receive(seq, "tool_result", asksBack);
/** The key of the message with these words. */
const keyOf = ({ messages }: Conversation, text: string) => {
  const found = messages.get().find((message) => message.text === text);
  assert.ok(found, `no "${text}"`);
  return found.key;
};
const card = (at: Conversation): TutorQuestion => {
  const part = at.messages.get().at(-1)!.parts.find(({ kind }) => kind === "question");
  assert.ok(part?.kind === "question");
  return part.card;
};
const withEvent = (message: SessionMessage, type: string, metadata: Json) => ({
  ...message, events: [{ type, source: "chat", stage: "", content: "", seq: 1, timestamp: 1,
    session_id: "s1", turn_id: "t0", metadata }],
}) as unknown as SessionMessage;
const learning = (over: Json = {}) => ({ preferences: {
  workspace_mode: "mastery_path", mastery_session_mode: "study", mastery_path_id: "p", ...over,
} }) as Partial<SessionDetail>;
const outline = (config: Json | null = { depth: "deep" }) => ({ s1: detail("s1", [
  { ...talk[0], attachments: [file], capability: "deep_research", metadata: { request_snapshot: {
    content: "Why?", capability: "deep_research", enabledTools: ["paper_search"],
    knowledgeBases: ["Signals"], persona: "calm", historyReferences: ["s7"],
  } } } as unknown as SessionMessage,
  withEvent({ ...talk[1], capability: "deep_research" }, "result", {
    outline_preview: true, topic: "Filters", sub_topics: [{ title: "Poles", overview: "" }],
    research_config: config,
  }),
]) });
const poles = [{ title: "Zeros", overview: "Where" }, { title: " ", overview: "left out" }];

/** The student is back in the first version while the second is being answered. */
async function waitingVersion() {
  // Its key is not made of its id.
  const question = { ...talk[0], metadata: { client_submission_id: "sub" } };
  const all = await open("s1", {}, { s1: detail("s1", [question, talk[1]]) });
  await all.at.editQuestion(keyOf(all.at, "Why?"), "Why really?");
  await pass(200);
  named();
  all.at.showVersion(1);
  return all;
}

/** A new wording of "Why not?" came back to the composer. */
async function reworded(over?: Parameters<typeof page>[0]) {
  const page = await open("s3", over);
  await page.at.editQuestion(keyOf(page.at, "Why not?"), "Look");
  await pass(200);
  refuse("attachment_unavailable");
  page.at.tookReturned();
  return page;
}

/** A page on which the tutor waits for an answer. */
async function waiting() {
  const at = await open();
  await at.at.ask({ text: "And then?" });
  await pass(200);
  named();
  asksTutor(2);
  return at;
}

const resolved = {
  ask_user_resolved: true, ask_user_tool_call_id: "c", reply_preview: "The first",
};
const other = { ...resolved, reply_preview: "Something else" };
/** What the server has when it says that nothing waits for the reply. */
const outcomes: Record<string, {
  arrive(): void; row?: Json[]; isRunning?: boolean; taken: Taken; sent: string[];
  problem?: "replyUnconfirmed" | "alreadyAnswered";
}> = {
  "has it, and the page knows": { arrive: () => last().receive(3, "progress", resolved),
    taken: { text: true, files: false }, sent: [] },
  "has it, and an answer to the next question": { arrive: () => {
    last().receive(3, "progress", resolved);
    last().receive(4, "progress", { ...other, ask_user_tool_call_id: "d" });
  }, taken: { text: true, files: false }, sent: [] },
  "has it, and only the saved answer tells": { arrive: () => {}, row: [resolved],
    taken: { text: true, files: false }, sent: [] },
  "does not have it, as the saved answer tells": { arrive: () => {}, row: [], taken: all,
    sent: ["The first"] },
  "has nothing of that turn": { arrive: () => {}, taken: all, sent: ["The first"] },
  "is still at that turn": { arrive: () => {}, isRunning: true, taken: nothing, sent: [],
    problem: "replyUnconfirmed" },
  "has another one, and the page knows": { arrive: () => last().receive(3, "progress", other),
    taken: nothing, sent: [], problem: "alreadyAnswered" },
  "has another one, and only the saved answer tells": { arrive: () => {}, row: [other],
    taken: nothing, sent: [], problem: "alreadyAnswered" },
};

/** The saved conversation, in which the question of the tutor has this answer. */
function answeredWith(metadata: Json) {
  const answer = withEvent(saved(4, "assistant", "", 3), "tool_result", asksBack);
  const [asked] = answer.events!.map((event) => ({ ...event, turn_id: "t1" }));
  answer.events = [asked, { ...asked, type: "progress" as const, metadata }];
  return detail("s1", [...talk, saved(3, "user", "And then?", 2), answer]);
}
export { nothing, all, file, open, started, named, done, refuse, acknowledge, down, refusal, asksBack, asksTutor, keyOf, card, withEvent, learning, outline, poles, waitingVersion, reworded, waiting, resolved, other, outcomes, answeredWith };
