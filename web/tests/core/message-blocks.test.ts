// MIT-licensed project file (not derived from DeepTutor sources).
// How an assistant message splits into folded working-out, cards and answer text.
import assert from "node:assert/strict";
import test from "node:test";

import { answerStartOf, buildMessageBlocks, type MessageBlock } from "../../core/turn/message-blocks";
import type { MessageSegment } from "../../core/turn/message-segments";

const text = (key: string): MessageSegment => ({ kind: "text", text: `Text ${key}`, key });
const trace = (key: string): MessageSegment => ({ kind: "trace", events: [], key });
const askUser = (key: string, resolved: boolean): MessageSegment => ({
  kind: "ask_user",
  data: {
    payload: { intro: null, questions: [] },
    answers: resolved ? [] : null,
    resolved,
  },
  toolCallId: key,
  key,
});
const masteryQuestion = (key: string): MessageSegment => ({
  kind: "mastery_question",
  question: {
    questionId: key, prompt: "What is the period of sin(2t)?", questionType: "short_answer",
    objectiveName: "Periodic signals", difficulty: "easy", attempt: 1, options: [],
    allowFreeText: true,
  },
  toolCallId: key,
  key,
});

/** Each block as its kind and the keys of the segments in it. */
const shape = (blocks: MessageBlock[]) => blocks.map((block) =>
  block.kind === "process"
    ? `process:${block.segments.map(({ key }) => key).join(",")}`
    : `${block.kind}:${block.segment.key}`);

test("the answer starts after the last segment that is not text", () => {
  assert.equal(answerStartOf([text("a"), trace("b"), text("c"), text("d")]), 2);
  assert.equal(answerStartOf([text("a"), text("b")]), 0);
  assert.equal(answerStartOf([text("a"), trace("b")]), 2);
  assert.equal(answerStartOf([]), 0);
});

test("work before the answer folds into one process and the text after it is the answer", () => {
  const blocks = buildMessageBlocks([text("t1"), trace("w1"), text("t2"), trace("w2"), text("t3")], false);

  assert.deepEqual(shape(blocks), ["process:t1,w1,t2,w2", "answer:t3"]);
  assert.equal(blocks[0].key, "p-t1");
});

test("a waiting question stands on its own and an answered one folds with the work around it", () => {
  assert.deepEqual(
    shape(buildMessageBlocks([trace("w1"), askUser("q", false), trace("w2"), text("t")], false)),
    ["process:w1", "card:q", "process:w2", "answer:t"],
  );
  assert.deepEqual(
    shape(buildMessageBlocks([trace("w1"), askUser("q", true), trace("w2"), text("t")], false)),
    ["process:w1,q,w2", "answer:t"],
  );
});

test("presented pages and what the student sent meanwhile are cards, not working-out", () => {
  const blocks = buildMessageBlocks([
    trace("w1"),
    { kind: "source_view", pages: [{ title: "Page 3", preview_url: "/p/3" }], toolCallId: "r", key: "pages" },
    { kind: "user_input", messages: ["Slower, please"], key: "said" },
    trace("w2"),
    text("t"),
  ], false);

  assert.deepEqual(shape(blocks), ["process:w1", "card:pages", "card:said", "process:w2", "answer:t"]);
});

test("in ordinary chat only the text right before a question stays out of the fold", () => {
  const blocks = buildMessageBlocks(
    [text("explore"), trace("w1"), text("intro"), trace("w2"), masteryQuestion("mq")],
    false,
  );

  assert.deepEqual(shape(blocks), ["process:explore,w1", "answer:intro", "process:w2", "card:mq"]);
});

test("in a mastery turn every piece of teaching stays visible between the tool work", () => {
  const segments = [text("lesson"), trace("w1"), text("more"), trace("w2")];

  assert.deepEqual(
    shape(buildMessageBlocks(segments, true)),
    ["answer:lesson", "process:w1", "answer:more", "process:w2"],
  );
  assert.deepEqual(shape(buildMessageBlocks(segments, false)), ["process:lesson,w1,more,w2"]);
});

test("a mastery turn keeps all teaching before its question, even across tool work", () => {
  const blocks = buildMessageBlocks(
    [text("lesson"), trace("w1"), text("intro"), masteryQuestion("mq")],
    true,
  );

  assert.deepEqual(shape(blocks), ["answer:lesson", "process:w1", "answer:intro", "card:mq"]);
});
