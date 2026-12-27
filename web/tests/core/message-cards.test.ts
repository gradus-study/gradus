// MIT-licensed project file (not derived from DeepTutor sources).
// What an answer holds besides its text and its steps.
import assert from "node:assert/strict";
import test from "node:test";

import type { MessageItem } from "../../core/turn/conversation-state";
import { createMessageList, type Message, type Part } from "../../core/turn/messages";
import type { StreamEvent } from "../../core/turn/protocol";

type Json = Record<string, unknown>;

let seq = 0;
const event = (
  type: StreamEvent["type"], metadata: Json = {}, content = "", over: Partial<StreamEvent> = {},
): StreamEvent => ({
  type, source: "chat", stage: "", content, metadata, session_id: "s1", turn_id: "t1", seq: ++seq,
  timestamp: 0, ...over,
});
const tool = (metadata: Json, id = "c1", content = "") =>
  event("tool_result", { call_id: id, tool_metadata: metadata }, content);

type Row = Partial<MessageItem> & { events?: StreamEvent[] };
/** A conversation in which each row answers the question "Why?". */
const rowsOf = (...rows: Row[]): MessageItem[] => rows.flatMap((row, index) => [
  { id: 2 * index + 1, role: "user", content: "Why?", parentMessageId: index ? 2 * index : null },
  { id: 2 * index + 2, role: "assistant", content: "So.", parentMessageId: 2 * index + 1, ...row },
] as MessageItem[]);

function page() {
  const list = createMessageList();
  return (messages: MessageItem[], over: Json = {}, live?: Parameters<typeof list>[1]) => list({
    messages, selectedBranches: {}, isStreaming: false, activeTurnId: null, ...over,
  }, live);
}
const draw = (...rows: Row[]) => page()(rowsOf(...rows)).filter(({ from }) => from === "tutor");
const kinds = (message: Message) => message.parts.map(({ kind }) => kind);
const part = <K extends Part["kind"]>(message: Message, kind: K) => {
  const found = message.parts.find((item): item is Extract<Part, { kind: K }> => item.kind === kind);
  assert.ok(found, `no ${kind} in ${kinds(message)}`);
  return found;
};

const draftId = "a".repeat(32);

test("puts the cards of an answer below its text", () => {
  const [message] = draw({ events: [
    tool({ mastery_handoff: { kind: "open", path_id: "p", session_id: "s2", reason: "Go on" } }),
    tool({ mastery_handoff: { kind: "new", path_id: "p" } }, "c2"),
    tool({ creation_draft: { draft_id: draftId, kind: "skill", name: "Notes" } }, "c3"),
    tool({ setup_credential: {
      service: "search", label: "Search", settings_path: "/settings/search", reason: "No key",
    } }, "c4"),
  ] });
  assert.deepEqual(kinds(message).slice(-4),
    ["credential", "creationDraft", "studyLink", "studyLink"]);
  assert.deepEqual(part(message, "credential").credential, {
    service: "search", label: "Search", settingsPath: "/settings/search", reason: "No key",
  });
  assert.equal(part(message, "creationDraft").draft.name, "Notes");
  assert.equal(part(message, "studyLink").link.session_id, "s2");
  assert.equal(new Set(message.parts.map(({ key }) => key)).size, message.parts.length);
  assert.deepEqual(message.parts.slice(-4).map(({ isWork }) => isWork), [false, false, false, false]);
});

const proposal = (id: string, over: Json = {}) => event("progress", { tm_course_proposal: {
  proposal_id: id, kind: "create", status: "open", suggested_name: "Signals", ...over,
} });

test("shows a course proposal once, as the server has it now, and only when that is known", () => {
  const draw = page();
  const rows = rowsOf({ events: [proposal("p1"), proposal("p2")] }, { events: [proposal("p1")] });
  const found = (messages: readonly Message[]) => messages.map(({ parts }) => parts.flatMap(
    (item) => item.kind === "courseProposal" ? [item.proposal.proposal_id] : []));
  assert.deepEqual(found(draw(rows)).flat(), []);
  assert.deepEqual(found(draw(rows, {}, null)).flat(), []);
  assert.deepEqual(found(draw(rows, {}, {})), [[], ["p2"], [], ["p1"]]);
  assert.deepEqual(found(draw(rows, {}, { p2: { status: "dismissed" } })), [[], [], [], ["p1"]]);
  const named = draw(rows, {
    courseProposalUpdates: { p1: { proposal_id: "p1", suggested_name: "Systems" } },
  }, {});
  assert.equal(part(named[3], "courseProposal").proposal.suggested_name, "Systems");
  assert.equal(draw(rows, {
    courseProposalUpdates: { p1: { proposal_id: "p1", suggested_name: "Systems" } },
  }, {}), named);
});

const outline = [{ title: "Poles", overview: "Where they are" }];
const planned = (sub_topics = outline) => [
  event("tool_call", { call_id: "o1" }, "rag"), event("tool_result", { call_id: "o1" }, "found"),
  event("result", {
    outline_preview: true, sub_topics, topic: "Filters", research_config: { depth: "deep" },
  }), event("done", { usage_summary: { total_tokens: 10 } }),
];
const report = "# Filters\n\n## 1. A\n\na\n\n## 2. B\n\nb\n\n## 3. C\n\nc.";
const researching = () => [
  event("stage_start", {}, "", { stage: "researching" }),
  // Another turn can use the same ids again.
  event("tool_call", { call_id: "o1" }, "rag"), event("tool_result", { call_id: "o1" }, "found"),
];
/** The outline, and the report that follows it without a question in between. */
const research = (...events: StreamEvent[]): MessageItem[] => [
  ...rowsOf({ content: "1. Poles", capability: "deep_research", events: planned() }),
  { id: 3, role: "assistant", content: "", capability: "deep_research", parentMessageId: 2, events },
];

test("waits with an outline until it is confirmed", () => {
  const [message] = draw({ content: "1. Poles", capability: "deep_research", events: planned() });
  assert.deepEqual(kinds(message), ["steps", "research"]);
  const { key, isWork, kind, ...rest } = part(message, "research");
  assert.deepEqual(rest, {
    topic: "Filters", outline, state: "editing", config: { depth: "deep" },
  });
  assert.deepEqual([key, isWork, kind], ["research", false, "research"]);
  // An outline without any topic is only what the tutor wrote.
  const [empty] = draw({ content: "Which?", capability: "deep_research", events: planned([]) });
  assert.deepEqual([part(empty, "text").text, part(empty, "research").outline], ["Which?", []]);
});

test("makes one answer of an outline and its report", () => {
  const at = page();
  const before = at(research().slice(0, 2));
  const running = at(research(...researching()), { isStreaming: true, activeTurnId: "t2" });
  assert.equal(running.length, 2);
  assert.equal(running[1].key, before[1].key);
  assert.equal(running[1].id, 2);
  assert.equal(running[1].state, "writing");
  assert.deepEqual(kinds(running[1]), ["steps", "research", "steps"]);
  assert.equal(part(running[1], "research").state, "researching");
  assert.equal(running[1].parts[0].key, before[1].parts[0].key);

  const over = at(research(...researching(), event("result", { response: report }),
    event("done", { status: "completed", usage_summary: { total_tokens: 5 } })));
  assert.deepEqual(kinds(over[1]), ["steps", "research", "steps", "text"]);
  assert.deepEqual([over[1].state, part(over[1], "research").state], ["done", "done"]);
  assert.deepEqual([over[1].text, part(over[1], "text").text], [report, report]);
  assert.equal(over[1].usage?.answer.total_tokens, 15);
  assert.deepEqual(over[1].parts.slice(0, 3).map(({ key }) => key),
    running[1].parts.map(({ key }) => key));
  assert.equal(new Set(over[1].parts.map(({ key }) => key)).size, 4);
});

test("takes what follows a confirmed outline for its report before there is news of it", () => {
  const at = page();
  const writing = { isStreaming: true, activeTurnId: null };
  const before = at(research().slice(0, 2));
  const started = at(research(), writing);
  assert.deepEqual([started.length, started[1].key, started[1].state], [2, before[1].key, "writing"]);
  assert.equal(part(started[1], "research").state, "researching");

  // It could not be sent, and is tried again.
  const failed = at(research(event("error", { turn_terminal: true, status: "failed" }, "No server.")));
  assert.deepEqual([failed.length, failed[1].state, failed[1].problem, failed[1].canRetry],
    [2, "failed", "No server.", true]);
  assert.equal(part(failed[1], "research").state, "failed");
  const again = at(research().map((row) => row.id === 3 ? { ...row, id: -7 } : row), writing);
  assert.deepEqual([again.length, part(again[1], "research").state], [2, "researching"]);

  // The student asked for something else instead.
  const other = at([...research().slice(0, 2),
    { id: 3, role: "user", content: "Rather this", parentMessageId: 2 },
    { id: 4, role: "assistant", content: "", capability: "deep_research", parentMessageId: 3,
      events: [] }], writing);
  assert.equal(other.length, 4);
  assert.equal(part(other[1], "research").state, "editing");
});

test("keeps the parts of an outline apart from those of its report when more is read", () => {
  const at = page();
  const rows = research(...researching(), event("done", { status: "completed" }));
  const before = at(rows)[1].parts;
  const thought = [event("thinking", { call_id: "o1" }, "Hm."), event("content", {}, "First.")];
  const after = at(rows.map((row) => row.id === 2
    ? { ...row, events: [...thought, ...row.events ?? []] } : row))[1].parts;
  assert.equal(after.length, before.length + 1);
  assert.deepEqual(after.slice(1).map(({ key }) => key), before.map(({ key }) => key));
  assert.equal(new Set(after.map(({ key }) => key)).size, after.length);
});

test("says that a report has failed, and keeps what there is of it", () => {
  const rows = research(...researching(), event("content", {}, "# Filters"),
    event("error", { turn_terminal: true, retryable: true }, "No model."));
  rows[2].content = "# Filters";
  const [, message] = page()(rows);
  assert.deepEqual([message.state, message.problem, message.canRetry], ["failed", "No model.", true]);
  assert.equal(part(message, "research").state, "failed");
  assert.equal(part(message, "text").text, "# Filters");
});

const quizEvents = [
  event("tool_call", { call_id: "c1" }, "rag"),
  event("content", { call_kind: "quiz_question_emitted", question_index: 0,
    qa_pair: { question_id: "q_1", question: "2 + 2?", correct_answer: "4" } }, "2 + 2?"),
];

test("gives an old quiz and an old visualisation next to the text", () => {
  const [live] = draw({ content: "Try this.", capability: "deep_question", events: quizEvents });
  assert.deepEqual(kinds(live), ["steps", "text", "quiz"]);
  assert.equal(part(live, "text").text, "Try this.");
  const quiz = part(live, "quiz");
  assert.deepEqual([quiz.turnId, quiz.questions.map(({ question }) => question)], ["t1", ["2 + 2?"]]);
  const [summed] = draw({ capability: "deep_question", events: [event("result", {
    summary: { results: [{ qa_pair: { question_id: "q_2", question: "3?" } }] },
  })] });
  assert.equal(part(summed, "quiz").questions[0].question_id, "q_2");

  const drawing = event("result", { render_type: "svg", code: { language: "svg", content: "<svg/>" } });
  const [visual] = draw({ capability: "visualize", events: [drawing] });
  assert.deepEqual(kinds(visual), ["text", "visual"]);
  assert.equal(part(visual, "visual").visual.code.content, "<svg/>");
  const [other] = draw({ capability: "chat", events: [drawing, ...quizEvents.slice(1)] });
  assert.ok(!kinds(other).some((kind) => kind === "visual" || kind === "quiz"));
});

test("says what each answer cost", () => {
  const spent = (total_tokens: number) => event("done", { usage_summary: { total_tokens } });
  const [first, second, third] = draw({ events: [spent(3)] }, { events: [
    event("content", {}, "So."),
    spent(4),
  ] }, {});
  assert.deepEqual([first.usage?.answer.total_tokens, first.usage?.soFar.total_tokens], [3, 3]);
  assert.deepEqual([second.usage?.answer.total_tokens, second.usage?.soFar.total_tokens], [4, 7]);
  assert.equal(third.usage, undefined);
});

const listed = (...sources: Json[]) => event("sources", { sources });
const web = (url: string, n?: number) => ({ type: "web", url, ...(n ? { n } : {}) });

test("gives what the marks in an answer refer to", () => {
  const at = page();
  const events = [listed(web("https://a.org"), web("https://b.org", 1))];
  const before = at(rowsOf({ content: "So [1], [2].", events }));
  assert.deepEqual([before[1].sources["1"], before[1].sources["2"]],
    [{ kind: "web", url: "https://b.org" }, { kind: "web", url: "https://a.org" }]);
  assert.deepEqual(before[0].sources, {});
  // Read again, or with more steps, they are the same object.
  const after = at(rowsOf({ content: "So [1], [2].", events: [...structuredClone(events), tool({})] }));
  assert.notEqual(after[1], before[1]);
  assert.equal(after[1].sources, before[1].sources);

  // Teaching writes only the numbers that the server gave.
  const [taught] = draw({ capability: "tm_mastery", events });
  assert.deepEqual([taught.sources["1"], taught.sources["2"]],
    [{ kind: "web", url: "https://b.org" }, undefined]);
  const [helped] = draw({ capability: "tm_mastery", answeredBy: "academic", events });
  assert.ok(helped.sources["2"]);
});

test("gives the sources of a report, not those of its outline", () => {
  const rows = research(...researching(), listed(web("https://report.org", 1)),
    event("result", { response: report }), event("done", { status: "completed" }));
  rows[1].events!.push(listed(web("https://outline.org", 1), web("https://other.org", 2)));
  const [, message] = page()(rows);
  assert.deepEqual([message.sources["1"], message.sources["2"]],
    [{ kind: "web", url: "https://report.org" }, undefined]);
});
