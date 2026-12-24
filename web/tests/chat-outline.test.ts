// Modified by the Gradus project, 2026.
import test from "node:test";
import assert from "node:assert/strict";
import {
  anchorOfTick,
  buildChatOutline,
  isQuestionTick,
  messageHasPracticeOrGradeCard,
  plainTextPreview,
  tickKeyOf,
  turnAnchorKey,
} from "../lib/chat-outline";

type Msg = Parameters<typeof buildChatOutline>[0][number];

function conversation(): Msg[] {
  return [
    {
      id: 1,
      role: "user",
      content: "What is gradient descent?",
      parentMessageId: null,
    },
    {
      id: 2,
      role: "assistant",
      content: "It **walks** downhill.",
      parentMessageId: 1,
    },
    { id: 3, role: "user", content: "And momentum?", parentMessageId: 2 },
    {
      id: 4,
      role: "assistant",
      content: "It smooths the path.",
      parentMessageId: 3,
    },
  ];
}

test("one entry per user turn, numbered and paired with its reply", () => {
  const outline = buildChatOutline(conversation(), {});
  assert.equal(outline.length, 2);
  assert.deepEqual(
    outline.map((e) => [e.ordinal, e.title, e.reply]),
    [
      [1, "What is gradient descent?", "It walks downhill."],
      [2, "And momentum?", "It smooths the path."],
    ],
  );
});

test("entry keys match the anchor the bubble renders", () => {
  const messages = conversation();
  const outline = buildChatOutline(messages, {});
  // The bubble receives its index within the visible path; the outline
  // must key off the same pair so the rail can find the DOM node.
  assert.equal(outline[0].key, turnAnchorKey(messages[0], 0));
  assert.equal(outline[1].key, turnAnchorKey(messages[2], 2));
});

test("id-less rows fall back to a positional key", () => {
  assert.equal(turnAnchorKey({ id: 7 }, 3), "m7");
  assert.equal(turnAnchorKey({ id: -1700000 }, 3), "m-1700000");
  assert.equal(turnAnchorKey({}, 3), "i3");
});

test("only the selected edit branch earns ticks", () => {
  const messages: Msg[] = [
    { id: 1, role: "user", content: "first draft", parentMessageId: null },
    { id: 2, role: "assistant", content: "draft reply", parentMessageId: 1 },
    { id: 3, role: "user", content: "edited draft", parentMessageId: null },
    { id: 4, role: "assistant", content: "edited reply", parentMessageId: 3 },
  ];
  // Default: latest sibling wins.
  assert.deepEqual(
    buildChatOutline(messages, {}).map((e) => e.title),
    ["edited draft"],
  );
  // Switching the branch reshapes the rail with the transcript.
  assert.deepEqual(
    buildChatOutline(messages, { null: 1 }).map((e) => e.title),
    ["first draft"],
  );
});

test("backend-synthesised user rows are not navigable", () => {
  const messages: Msg[] = [
    { id: 1, role: "user", content: "Quiz me", parentMessageId: null },
    { id: 2, role: "assistant", content: "Here you go.", parentMessageId: 1 },
    {
      id: 3,
      role: "user",
      content: "[Quiz Performance] 3/5 correct",
      parentMessageId: 2,
    },
    { id: 4, role: "assistant", content: "Review these.", parentMessageId: 3 },
  ];
  assert.deepEqual(
    buildChatOutline(messages, {}).map((e) => e.title),
    ["Quiz me"],
  );
});

test("system grounding rows never break the question/reply pairing", () => {
  const messages: Msg[] = [
    { id: 1, role: "user", content: "Explain entropy", parentMessageId: null },
    { id: 2, role: "system", content: "context blob", parentMessageId: 1 },
    {
      id: 3,
      role: "assistant",
      content: "Disorder, measured.",
      parentMessageId: 2,
    },
  ];
  const outline = buildChatOutline(messages, {});
  assert.equal(outline[0].reply, "Disorder, measured.");
});

test("a content-free planning turn does not hide the real answer", () => {
  const messages: Msg[] = [
    {
      id: 1,
      role: "user",
      content: "Research LLM routing",
      parentMessageId: null,
    },
    { id: 2, role: "assistant", content: "", parentMessageId: 1 },
    {
      id: 3,
      role: "assistant",
      content: "Here is the report.",
      parentMessageId: 2,
    },
  ];
  assert.equal(buildChatOutline(messages, {})[0].reply, "Here is the report.");
});

test("weights are relative to the longest question in the session", () => {
  const messages: Msg[] = [
    { id: 1, role: "user", content: "hi", parentMessageId: null },
    { id: 2, role: "assistant", content: "hello", parentMessageId: 1 },
    { id: 3, role: "user", content: "x".repeat(120), parentMessageId: 2 },
  ];
  const [short, long] = buildChatOutline(messages, {});
  assert.equal(long.weight, 1);
  assert.ok(short.weight > 0 && short.weight < 0.3);
});

test("empty session yields no ticks", () => {
  assert.deepEqual(buildChatOutline([], {}), []);
});

function cardConversation(): Msg[] {
  return [
    { id: 1, role: "user", content: "Start vectors", parentMessageId: null },
    {
      id: 2,
      role: "assistant",
      content: "A vector has magnitude and direction.",
      parentMessageId: 1,
      events: [
        {
          type: "tool_result",
          source: "mastery",
          stage: "responding",
          content: "",
          metadata: {
            tool_metadata: {
              mastery_question: {
                question_id: "q-practice",
                prompt: "Which vector is a unit vector?",
                question_type: "choice",
              },
            },
          },
          session_id: "synthetic-session",
          turn_id: "synthetic-turn",
          seq: 1,
          timestamp: 0,
        },
      ],
    },
  ];
}

test("questions-only mode keeps the reading companion off card ticks", () => {
  const messages = cardConversation();
  assert.deepEqual(
    buildChatOutline(messages, {}).map((entry) => entry.kind ?? "question"),
    ["question", "card"],
  );

  const questions = buildChatOutline(messages, {}, { questionsOnly: true });
  assert.deepEqual(
    questions.map((entry) => entry.kind ?? "question"),
    ["question"],
  );
  assert.deepEqual(
    questions.map((entry) => [entry.ordinal, entry.title]),
    [[1, "Start vectors"]],
  );
});

test("a card earns a unique key and jumps to its message row", () => {
  const entries = buildChatOutline(cardConversation(), {});
  const keys = entries.map((entry) => entry.key);
  assert.equal(new Set(keys).size, keys.length, keys.join(","));

  const card = entries.find((entry) => entry.kind === "card");
  assert.equal(card?.key, "m2:card");
  assert.equal(card?.tickKey, "m2:card");
  assert.equal(anchorOfTick(card?.key ?? ""), "m2");
  assert.equal(tickKeyOf(entries[0]), "m1");
  assert.equal(tickKeyOf(card!), "m2:card");
  assert.equal(isQuestionTick("m1"), true);
  assert.equal(isQuestionTick("m2:card"), false);
  assert.equal(card?.weight, 0.45);
  assert.equal(entries[0].weight, 1);
});

test("practice and grade payloads earn cards without changing question numbering", () => {
  const messages = cardConversation();
  const event = messages[1].events![0];
  messages.push(
    { id: 3, role: "user", content: "My answer", parentMessageId: 2 },
    {
      id: 4,
      role: "assistant",
      content: "Your answer was reviewed.",
      parentMessageId: 3,
      events: [{ ...event, metadata: { grade_review: { result: "correct" } } }],
    },
  );
  const outline = buildChatOutline(messages, {});
  assert.deepEqual(
    outline.map((entry) => [entry.kind ?? "question", entry.ordinal]),
    [
      ["question", 1],
      ["card", 0],
      ["question", 2],
      ["card", 0],
    ],
  );
  assert.equal(outline[3].weight, 0.45);
  for (const metadata of [
    { mastery_grade: { result: "correct" } },
    { tool_metadata: { grade_review: { result: "correct" } } },
    { practice_card: {} },
    { call_kind: "practice_card_emitted" },
    { call_kind: "grade_review_emitted" },
  ]) {
    assert.equal(
      messageHasPracticeOrGradeCard({ events: [{ ...event, metadata }] }),
      true,
    );
  }
  assert.equal(
    messageHasPracticeOrGradeCard({ events: [{ ...event, metadata: {} }] }),
    false,
  );
});

test("preview flattens markdown to one readable line", () => {
  assert.equal(
    plainTextPreview("# Title\n\nSome **bold** and `code` text."),
    "Title Some bold and code text.",
  );
  assert.equal(
    plainTextPreview("See [the docs](https://example.com/a?b=c) for more."),
    "See the docs for more.",
  );
  assert.equal(plainTextPreview("![diagram](a.png)\n\nAfter."), "After.");
  assert.equal(
    plainTextPreview("Before\n```py\nprint('x')\n```\nAfter"),
    "Before After",
  );
  assert.equal(
    plainTextPreview("- one\n- two\n\n> quoted\n\n---\n\n1. three"),
    "one two quoted three",
  );
});

test("preview survives an unterminated code fence mid-stream", () => {
  assert.equal(plainTextPreview("Here:\n```py\nprint('x')"), "Here:");
});

test("preview truncates on a character budget with an ellipsis", () => {
  const long = plainTextPreview("word ".repeat(80), 40);
  assert.ok(long.length <= 41, long);
  assert.ok(long.endsWith("…"));
});
