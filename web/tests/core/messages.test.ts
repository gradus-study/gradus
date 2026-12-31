// MIT-licensed project file (not derived from DeepTutor sources).
// What a page draws of a conversation, made from the state the reducer keeps.
import assert from "node:assert/strict";
import test from "node:test";

import { createConversationReducer, type Action } from "../../core/turn/conversation-reducer";
import {
  createSessionEntry,
  ensureSelectedSession,
  initialState,
  type ProviderState,
} from "../../core/turn/conversation-state";
import { createMessageList, type Message, type Part } from "../../core/turn/messages";
import type { StreamEvent } from "../../core/turn/protocol";
import { hydrateMessages } from "../../core/turn/saved-conversation";
import type { SessionMessage } from "../../core/turn/session-message";

type Json = Record<string, unknown>;

test("saved empty partner config fails instead of being silently stripped", () => {
  assert.throws(
    () => hydrateMessages([
      saved(1, "user", "Question", null, {
        metadata: { request_snapshot: {
          content: "Question", capability: "chat", config: { partner_group_references: [] },
        } },
      }),
    ]),
    /Unsupported chat configuration field: partner_group_references/,
  );
});

test("saved partner history references fail instead of being silently stripped", () => {
  assert.throws(
    () => hydrateMessages([
      saved(1, "user", "Question", null, {
        metadata: { request_snapshot: {
          content: "Question", capability: "chat", historyReferences: ["partner:old:session"],
        } },
      }),
    ]),
    /partner-prefixed references are retired/,
  );
});

test("unknown saved request snapshot fields fail hydration", () => {
  assert.throws(
    () =>
      hydrateMessages([
        saved(1, "user", "Question", null, {
          metadata: { request_snapshot: { content: "Question", future_unknown: true } },
        }),
      ]),
    /Unsupported request snapshot field: future_unknown/,
  );
});

const saved = (
  id: number, role: "user" | "assistant" | "system", content: string, parent: number | null,
  over: Partial<SessionMessage> = {},
): SessionMessage => ({
  id, session_id: "s1", role, content, events: [], attachments: [], created_at: id,
  parent_message_id: parent, ...over,
});

let seq = 0;
const event = (
  type: StreamEvent["type"], metadata: Json = {}, content = "", turn = "t1",
): StreamEvent => ({
  type, source: "chat", stage: "", content, metadata, session_id: "s1", turn_id: turn,
  seq: ++seq, timestamp: 0,
});
const said = (content: string) => event("content", {}, content);
const searched = (offset?: number) => [
  event("tool_call", { call_id: "c1" }, "rag"),
  event("tool_result", {
    call_id: "c1", ...(offset === undefined ? {} : { assistant_content_offset: offset }),
  }, "three pages"),
];
const card = (id: string, offset?: number) => event("tool_result", {
  tool_call_id: id,
  tool_metadata: { ask_user: { intro: "One thing.", questions: [{ id: "q1", prompt: "Which?" }] } },
  ...(offset === undefined ? {} : { assistant_content_offset: offset }),
});
const answered = (id: string) => event("progress", {
  ask_user_resolved: true, ask_user_tool_call_id: id, answers: [{ questionId: "q1", text: "B" }],
});
const posed = (id: string) => event("tool_result", {
  tool_metadata: { mastery_question: { question_id: id, prompt: "2 + 2?" } },
});
const graded = (id: string) => event("tool_result", {
  tool_metadata: { mastery_grade: { result: { question_id: id, is_correct: true } } },
}, "", "t2");

/** A page on the conversation, which says after each change what it draws. */
function page(...messages: SessionMessage[]) {
  const reduce = createConversationReducer({ responseLanguage: () => "en" });
  const list = createMessageList();
  let state = initialState;
  let drawn: readonly Message[] = [];
  const at = {
    get drawn() { return drawn; },
    get session() { return ensureSelectedSession(state, () => "en"); },
    do(...actions: Action[]) {
      for (const action of actions) state = reduce(state, action);
      drawn = list(at.session);
      return drawn;
    },
    read(...rows: SessionMessage[]) {
      return at.do({
        type: "LOAD_SESSION", key: "s1", sessionId: "s1", title: "", messages: hydrateMessages(rows),
        selectedBranches: at.session.selectedBranches,
      });
    },
    ask(content: string, submissionId?: string) {
      const parentMessageId = at.session.messages.at(-1)?.id ?? null;
      return at.do(
        { type: "ADD_USER_MSG", key: "s1", content, parentMessageId,
          failedSubmissionId: submissionId },
        { type: "STREAM_START", key: "s1", startedAt: 1 },
      );
    },
    get: (...events: StreamEvent[]) => at.do(
      ...events.map((item) => ({ type: "STREAM_EVENT", key: "s1", event: item }) as const)),
    end: (status: "completed" | "failed" | "cancelled" = "completed") =>
      at.do({ type: "STREAM_END", key: "s1", status, turnId: "t1" }),
  };
  at.do({ type: "SELECT_SESSION", key: "s1" });
  at.read(...messages);
  return at;
}
const kinds = (message: Message) => message.parts.map(({ kind }) => kind);
const keys = (messages: readonly Message[]) =>
  messages.map(({ key, parts }) => [key, ...parts.map((part) => part.key)]);
const part = <K extends Part["kind"]>(message: Message, kind: K) =>
  message.parts.find((item): item is Extract<Part, { kind: K }> => item.kind === kind)!;

const whyAndSo = () => [saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)];

test("draws a question and its answer through a turn", () => {
  const at = page(...whyAndSo());
  const states = () => at.drawn.slice(2).map(({ from, state }) => [from, state]);
  at.ask("And then?", "sub");
  assert.deepEqual(states(), [["student", "sending"], ["tutor", "writing"]]);
  assert.deepEqual(at.drawn[3].parts, []);
  at.get(said("Let me look. "), ...searched(), said("Then this."));
  assert.deepEqual(states(), [["student", "sent"], ["tutor", "writing"]]);
  assert.deepEqual(kinds(at.drawn[3]), ["text", "steps", "text"]);
  at.end();
  assert.deepEqual(states(), [["student", "sent"], ["tutor", "done"]]);
  assert.equal(at.drawn[2].text, "And then?");
  assert.equal(at.drawn[3].text, "Let me look. Then this.");
});

test("records the reason a reply ended for the live announcement", () => {
  for (const [status, problem, expected] of [
    ["completed", undefined, "completed"],
    ["failed", undefined, "failed"],
    ["cancelled", undefined, "stopped"],
    ["failed", "connectionLost", "interrupted"],
  ] as const) {
    const at = page(...whyAndSo());
    at.ask("And then?");
    at.end(status);
    if (problem) {
      const reduce = createConversationReducer({ responseLanguage: () => "en" });
      let state: ProviderState = {
        ...initialState,
        selectedKey: "s1",
        sessions: { s1: createSessionEntry("s1", "en") },
      };
      state = reduce(state, {
        type: "STREAM_END", key: "s1", status, problem, turnId: "t1",
      }) as ProviderState;
      assert.equal(ensureSelectedSession(state, () => "en").lastTurnOutcome, expected);
    } else {
      assert.equal(at.session.lastTurnOutcome, expected);
    }
  }
});

test("keeps the object of every message that has not changed", () => {
  const at = page(
    ...whyAndSo(),
    saved(3, "user", "How?", 2), saved(4, "assistant", "So.Thus.", 3, { events: searched(3) }),
  );
  const [first, second, third, fourth] = at.drawn;
  assert.deepEqual(kinds(fourth), ["text", "steps", "text"]);
  at.ask("And then?", "sub");
  at.get(said("Let me look. "), ...searched());
  const before = at.drawn;
  assert.ok([first, second, third, fourth].every((message, index) => message === before[index]));
  at.get(said("Then"));
  at.get(said(" this."));
  assert.ok(before.slice(0, 5).every((message, index) => message === at.drawn[index]));
  const answer = at.drawn[5];
  assert.notEqual(answer, before[5]);
  // Within the answer only the text that grows is another object.
  assert.deepEqual(answer.parts.slice(0, 2).map((item, index) => item === before[5].parts[index]),
    [true, true]);

  const all = at.drawn;
  at.do({ type: "STREAM_TOUCH", key: "s1" });
  assert.equal(at.drawn, all);
});

test("keeps the objects when the same conversation is read again", () => {
  const rows = () => [
    ...whyAndSo(),
    saved(3, "user", "How?", 2, { attachments: [{ type: "image", id: "f", filename: "a.png" }] }),
    saved(4, "assistant", "So.Thus.", 3, { events: [card("k", 3)].map((item) => ({ ...item, seq: 1 })) }),
  ];
  const at = page(...rows());
  const before = at.drawn;
  assert.equal(at.read(...rows()), before);
  const more = at.read(...rows(), saved(5, "user", "Next", 4));
  assert.ok(before.every((message, index) => message === more[index]));
});

test("keeps the keys when a turn is saved and when it is read again", () => {
  const at = page(...whyAndSo());
  at.ask("And then?", "sub");
  at.get(said("Let me look."), ...searched(), said("Then "), card("k"), answered("k"), said("this."));
  const live = keys(at.drawn);
  assert.deepEqual(kinds(at.drawn[3]), ["text", "steps", "text", "question", "text"]);
  assert.equal(new Set(live.map(([key]) => key)).size, 4);
  at.end();
  assert.deepEqual(keys(at.drawn), live);
  at.do({
    type: "RECONCILE_TURN", key: "s1", turnId: "t1", userMessageId: 3, assistantMessageId: 4,
  });
  assert.deepEqual([at.drawn[2].id, at.drawn[3].id], [3, 4]);
  assert.deepEqual(keys(at.drawn), live);
  // What the server keeps has no text events, only where each thing stood in the text.
  at.read(
    ...whyAndSo(),
    saved(3, "user", "And then?", 2, { metadata: { client_submission_id: "sub" } }),
    saved(4, "assistant", "Let me look.Then this.", 3, {
      events: [...searched(12), card("k", 17), answered("k")],
    }),
  );
  assert.deepEqual(kinds(at.drawn[3]), ["text", "steps", "text", "question", "text"]);
  assert.deepEqual(keys(at.drawn), live);
});

test("tells the versions of a question, each with a key of its own", () => {
  const at = page(
    ...whyAndSo(), saved(3, "user", "Why really?", null), saved(4, "assistant", "Hm.", 3),
    saved(5, "user", "Why then?", null), saved(6, "assistant", "Ah.", 5),
  );
  const show = (childId: number) => at.do({
    type: "SET_SELECTED_BRANCH", key: "s1", parentKey: "null", childId,
  });
  const seen = [1, 3, 5].map((id) => {
    show(id);
    return [at.drawn[0].key, at.drawn[0].versions, at.drawn[1].versions];
  });
  assert.equal(new Set(seen.map(([key]) => key)).size, 3);
  assert.deepEqual(seen.map(([, ...versions]) => versions), [
    [{ index: 1, total: 3, previous: null, next: 3 }, null],
    [{ index: 2, total: 3, previous: 1, next: 5 }, null],
    [{ index: 3, total: 3, previous: 3, next: null }, null],
  ]);
});

test("says whether a question of the tutor can still be answered", () => {
  const at = page(...whyAndSo());
  at.ask("And then?");
  at.get(event("progress", {
    ask_user_draft: { intro: "One thing.", questions: [] }, draft_call_id: "k",
  }));
  const question = () => part(at.drawn[3], "question").card;
  const { key } = question();
  assert.equal(question().state, "writing");
  at.get(card("k"));
  assert.deepEqual([question().state, question().turnId, question().intro, question().key],
    ["open", "t1", "One thing.", key]);
  at.get(answered("k"));
  assert.deepEqual([question().state, question().answers],
    ["answered", [{ questionId: "q1", text: "B" }]]);

  // The turn is over, and nothing waits for the answer.
  at.read(...whyAndSo(), saved(3, "user", "And then?", 2),
    saved(4, "assistant", "", 3, { events: [card("k")] }));
  assert.equal(question().state, "over");
});

test("shows the grade of a practice question that comes a turn later", () => {
  const at = page(
    saved(1, "user", "Ask me", null), saved(2, "assistant", "Here.", 1, { events: [posed("p")] }),
  );
  const practice = () => part(at.drawn[1], "practice");
  assert.deepEqual([practice().question.prompt, practice().grade, practice().skipped],
    ["2 + 2?", null, false]);
  at.ask("4");
  at.get(graded("p"));
  assert.equal(practice().grade?.isCorrect, true);
  const before = at.drawn[1];
  at.get(said("Right."));
  assert.equal(at.drawn[1], before);
});

test("reopens a practice question whose answer was refused", () => {
  const at = page(
    saved(1, "user", "Ask me", null), saved(2, "assistant", "Here.", 1, { events: [posed("p")] }),
  );
  at.ask("4");
  const refused = () => event("tool_result", {
    tool_metadata: { mastery_answer_rejected: { question_id: "p" } },
  });
  at.get(refused());
  const first = part(at.drawn[1], "practice").refusal;
  assert.ok(first);
  at.get(refused());
  assert.notEqual(part(at.drawn[1], "practice").refusal, first);
});

test("says why an answer ended", () => {
  for (const [status, state, problem] of [
    ["cancelled", "stopped", undefined], ["failed", "failed", "No model."],
  ] as const) {
    const at = page(...whyAndSo());
    at.ask("And then?");
    at.get(said("Then "), event("error", {}, "No model."));
    at.end(status);
    assert.deepEqual([at.drawn[3].state, at.drawn[3].problem], [state, problem]);
  }
  const at = page(...whyAndSo());
  at.ask("And then?");
  at.end();
  assert.deepEqual([at.drawn[3].state, at.drawn[3].problem], ["failed", undefined]);
});

test("says what became of a question without an answer", () => {
  const orphaned = { orphaned_failed_turn: {
    turn_id: "t0", error: "No model.", failure_code: "", retryable: true, finished_at: 1,
  } };
  const at = page(...whyAndSo(), saved(3, "user", "How?", 2, { metadata: orphaned }));
  assert.deepEqual([at.drawn[2].state, at.drawn[2].problem], ["failed", "No model."]);
  at.read(...whyAndSo(), saved(3, "user", "How?", 2, { metadata: orphaned }),
    saved(4, "assistant", "So.", 3));
  assert.deepEqual([at.drawn[2].state, at.drawn[2].problem], ["sent", undefined]);

  at.ask("And then?", "sub");
  const { key } = at.drawn[4];
  at.do({ type: "STREAM_END", key: "s1", status: "failed", submissionFailed: true });
  assert.deepEqual([at.drawn[4].state, at.drawn[4].caution, at.drawn[4].key],
    ["unsent", undefined, key]);
  at.do({ type: "SET_SUBMISSION_PERSISTENCE", key: "s1", submissionId: "sub", saved: false });
  assert.equal(at.drawn[4].caution, "notSaved");
});

test("places pages and what was said in between, and leaves out what nobody wrote", () => {
  const source = { title: "Page 3", presentation: "teaching",
    preview_url: "/api/knowledge-bases/kb/source-page?page=3" };
  const other = { ...source, title: "Page 4", preview_url: `${source.preview_url}4` };
  const at = page(
    saved(1, "user", "[Quiz Performance] 3 of 4", null),
    saved(2, "assistant", "See.", 1, { events: [
      event("tool_call", { call_id: "c1" }, "rag"),
      event("tool_result", { call_id: "c1", tool_metadata: { presented_sources: [source] } }),
      event("progress", { trace_kind: "user_input", user_inputs: [{ content: "Shorter" }] }),
      event("sources", { sources: [source, other] }),
    ] }),
    saved(3, "system", "Two sections moved", 2, {
      metadata: { notice: "draft_edit_summary", version: 2 },
    }),
  );
  assert.deepEqual(at.drawn.map(({ from }) => from), ["tutor", "notice"]);
  const [answer, notice] = at.drawn;
  assert.deepEqual(answer.parts.flatMap((item) => item.kind === "pages"
    ? [item.pages.map(({ title }) => title)] : item.kind === "added" ? [item.texts] : []),
  [["Page 3"], ["Shorter"], ["Page 4"]]);
  assert.deepEqual([notice.text, notice.notice?.version], ["Two sections moved", 2]);
});

test("says when an answer is written in the format of teaching", () => {
  const at = page(saved(1, "user", "Why?", null),
    saved(2, "assistant", "So.", 1, { capability: "tm_mastery" }));
  assert.equal(part(at.drawn[1], "text").format, "tm.presentation.v2");
  assert.equal(part(page(...whyAndSo()).drawn[1], "text").format, undefined);
});

test("gives two answers below one question a key each", () => {
  const { drawn } = page(...whyAndSo(), saved(3, "assistant", "And so.", 2));
  assert.equal(new Set(drawn.map(({ key }) => key)).size, 3);
});

test("keeps the key of a card when the text before it is saved as one", () => {
  const at = page(...whyAndSo());
  at.ask("And then?", "sub");
  at.get(said("One. "), event("progress", { trace_kind: "call_status", call_id: "r2" }),
    said("Two."), card("k"));
  const { key } = part(at.drawn[3], "question");
  at.read(...whyAndSo(),
    saved(3, "user", "And then?", 2, { metadata: { client_submission_id: "sub" } }),
    saved(4, "assistant", "One. Two.", 3, { events: [card("k", 9)] }));
  assert.deepEqual(kinds(at.drawn[3]), ["text", "question"]);
  assert.equal(part(at.drawn[3], "question").key, key);
});

test("notices that an answer is over when nothing in it has changed", () => {
  const list = createMessageList();
  const session = {
    messages: hydrateMessages(whyAndSo()), selectedBranches: {}, activeTurnId: null,
  };
  assert.deepEqual([true, false].map((isStreaming) => list({ ...session, isStreaming })[1].state),
    ["writing", "done"]);
});

const report = {
  filename: "report.pdf", url: "/files/outputs/report.pdf", mime_type: "application/pdf",
};
test("has a file that the answer made before and after it is saved", () => {
  const at = page(...whyAndSo());
  at.ask("Write it down", "sub");
  at.get(event("tool_call", { call_id: "c1" }, "exec"),
    event("tool_result", { call_id: "c1", tool_metadata: { artifacts: [report] } }));
  const urls = () => at.drawn[3].files.map(({ url }) => url);
  assert.deepEqual(urls(), [report.url]);
  at.get(said("Here."));
  at.end();
  assert.deepEqual(urls(), [report.url]);
  at.read(...whyAndSo(), saved(3, "user", "Write it down", 2), saved(4, "assistant", "Here.", 3, {
    attachments: [{ type: "document", generated: true, ...report }],
    events: [event("tool_result", { call_id: "c1", tool_metadata: { artifacts: [report] } })],
  }));
  assert.deepEqual(urls(), [report.url]);
});

test("keeps the key of each run of steps whatever else is read of the work", () => {
  const at = page();
  const thought = (id: string) => event("thinking", { call_id: id }, "Hm.");
  const call = (id: string, offset: number) => event(
    "tool_call", { call_id: id, assistant_content_offset: offset }, "rag");
  const found = () => new Map(at.drawn[1].parts.flatMap((item) => item.kind !== "steps" ? []
    : item.events.flatMap(({ type, metadata }): [unknown, string][] =>
      type === "tool_call" ? [[metadata.call_id, item.key]] : [])));
  at.ask("Why?", "sub");
  at.get(thought("r1"));
  const { key } = part(at.drawn[1], "steps");
  at.get(call("c1", 0));
  assert.equal(found().get("c1"), key);
  const full = [thought("r1"), call("c1", 0), said("One."), thought("r2"), said("Two."),
    call("c2", 8), said("Three.")];
  at.get(...full.slice(2));
  const live = found();
  assert.equal(new Set(live.values()).size, 2);
  const answer = (events: StreamEvent[]) => at.read(
    saved(1, "user", "Why?", null, { metadata: { client_submission_id: "sub" } }),
    saved(2, "assistant", "One.Two.Three.", 1, { events }));
  // The server first gives the calls alone, and all of the work when it is asked for it.
  answer([call("c1", 0), call("c2", 8)]);
  assert.deepEqual(found(), live);
  answer(full);
  assert.equal(at.drawn[1].parts.filter(({ kind }) => kind === "steps").length, 3);
  assert.deepEqual(found(), live);

  // The same on a page that has never seen the turn.
  const fresh = page(saved(1, "user", "Why?", null),
    saved(2, "assistant", "One.Two.Three.", 1, { events: [call("c1", 0), call("c2", 8)] }));
  const keysOf = () => fresh.drawn[1].parts.flatMap((item) => item.kind === "steps" &&
    item.events.some(({ type }) => type === "tool_call") ? [item.key] : []);
  const before = keysOf();
  assert.equal(before.length, 2);
  fresh.read(saved(1, "user", "Why?", null),
    saved(2, "assistant", "One.Two.Three.", 1, { events: full }));
  assert.deepEqual(keysOf(), before);
});

test("keeps the key of steps that a round goes on with below its text", () => {
  const at = page();
  at.ask("Why?");
  at.get(event("thinking", { call_id: "r1" }, "Hm."), said("One."),
    event("thinking", { call_id: "r1" }, "Wait."));
  const live = keys(at.drawn);
  at.get(event("tool_call", { call_id: "c1" }, "rag"));
  assert.deepEqual(keys(at.drawn), live);
});

test("does not take text back when a step follows it", () => {
  const at = page(...whyAndSo());
  at.ask("And then?");
  at.get(said("One. "), event("progress", { trace_kind: "call_status", call_id: "r2" }),
    said("Two."));
  const { key, text } = part(at.drawn[3], "text");
  assert.equal(text, "One. Two.");
  at.get(...searched());
  assert.deepEqual(kinds(at.drawn[3]), ["text", "steps"]);
  assert.deepEqual([part(at.drawn[3], "text").key, part(at.drawn[3], "text").text], [key, text]);
});

test("says what can be tried again", () => {
  const failure = (retryable: boolean) => ({ orphaned_failed_turn: {
    turn_id: "t0", error: "", failure_code: "", retryable, finished_at: 1,
  } });
  for (const retryable of [true, false]) {
    const at = page(saved(1, "user", "Why?", null, { metadata: failure(retryable) }));
    assert.equal(at.drawn[0].canRetry, retryable);
  }
  // An answer that failed can be tried again whatever the server says, and mostly it says nothing.
  for (const told of [{ retryable: true }, { retryable: false }, {}]) {
    const at = page(saved(1, "user", "Why?", null), saved(2, "assistant", "So", 1, {
      events: [event("error", { turn_terminal: true, ...told }, "No model.")],
    }));
    assert.deepEqual(at.drawn.map(({ canRetry }) => canRetry), [false, true]);
  }
  const at = page();
  at.ask("Why?", "sub");
  at.do({ type: "STREAM_END", key: "s1", status: "failed", submissionFailed: true });
  assert.equal(at.drawn[0].canRetry, true);
  // Its files or settings are lost, so sending the same again is not possible.
  const messages = at.session.messages.map((item) => ({ ...item, failedSubmissionNeedsReview: true }));
  const [question] = createMessageList()({ ...at.session, messages });
  assert.deepEqual([question.caution, question.canRetry], ["review", false]);
});

test("tells the work from the answer", () => {
  const isWork = (message: Message) => message.parts.map((item) => [item.kind, item.isWork]);
  const at = page();
  at.ask("Why?");
  at.get(said("Let me look."), ...searched(), card("k"));
  assert.deepEqual(isWork(at.drawn[1]), [["text", true], ["steps", true], ["question", false]]);
  assert.equal(at.drawn[1].isWorkOver, false);
  at.get(answered("k"), said("So."),
    event("progress", { trace_kind: "call_status", call_state: "complete", call_role: "finish" }));
  assert.deepEqual(isWork(at.drawn[1]),
    [["text", true], ["steps", true], ["question", true], ["text", false]]);
  assert.equal(at.drawn[1].isWorkOver, true);

  // A lesson stands on its own even when more work comes after it.
  const lesson = (over: Partial<SessionMessage>) => page(saved(1, "user", "Why?", null),
    saved(2, "assistant", "A lesson.", 1, { events: searched(9), ...over })).drawn[1];
  assert.deepEqual(isWork(lesson({ capability: "chat" })), [["text", true], ["steps", true]]);
  assert.deepEqual(isWork(lesson({ capability: "tm_mastery" })), [["text", false], ["steps", true]]);
  assert.deepEqual(isWork(lesson({ capability: "tm_mastery", metadata: { answered_by: "academic" } })),
    [["text", true], ["steps", true]]);
});

test("tells two runs of steps of the same round apart", () => {
  const rows = () => [saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1, { events: [
    { ...event("thinking", { call_id: "r1" }, "Hm."), seq: 1 }, { ...said("So."), seq: 2 },
    { ...event("thinking", { call_id: "r1" }, "Wait."), seq: 3 },
  ] })];
  const at = page(...rows());
  const { drawn } = at;
  assert.deepEqual(kinds(drawn[1]), ["steps", "text", "steps"]);
  assert.equal(new Set(drawn[1].parts.map(({ key }) => key)).size, 3);
  assert.equal(at.read(...rows()), drawn);
});

test("keeps the keys of calls when the thoughts around them are read as well", () => {
  // The round thinks and calls, writes, and calls once more under its own id.
  const call = (id: string, offset: number) => event(
    "tool_call", { call_id: id, assistant_content_offset: offset }, "rag");
  const calls = [call("c0", 0), call("r1", 4)];
  const full = [event("thinking", { call_id: "r1" }, "Hm."), calls[0],
    event("content", { call_id: "r1" }, "One."), calls[1], said("End.")];
  const rows = (events: StreamEvent[]) => [saved(1, "user", "Why?", null, {
    metadata: { client_submission_id: "sub" },
  }), saved(2, "assistant", "One.End.", 1, { events })];
  const found = (at: ReturnType<typeof page>) => at.drawn[1].parts.flatMap((item) =>
    item.kind === "steps" ? [item.key] : []);

  const fresh = page(...rows(calls));
  const before = found(fresh);
  assert.equal(new Set(before).size, 2);
  fresh.read(...rows(full));
  assert.deepEqual(found(fresh), before);

  const at = page();
  at.ask("Why?", "sub");
  for (const next of full) at.get(next);
  const live = found(at);
  at.read(...rows(calls));
  assert.deepEqual(found(at), live);
  at.read(...rows(full));
  assert.deepEqual(found(at), live);
});

test("keeps the keys when the same work is read again", () => {
  // The first run has only a thought, and the second a call under the same id.
  const events = [event("thinking", { call_id: "r1" }, "Hm."), said("One."),
    event("tool_call", { call_id: "r1" }, "rag")];
  const rows = () => [saved(1, "user", "Why?", null),
    saved(2, "assistant", "One.", 1, { events: events.map((item) => ({ ...item })) })];
  const at = page(...rows());
  const { drawn } = at;
  assert.deepEqual(kinds(drawn[1]), ["steps", "text", "steps"]);
  assert.equal(at.read(...rows()), drawn);
});
