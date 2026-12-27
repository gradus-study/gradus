// Modified by the Gradus project, 2026.
// Tests for streaming question previews and their promotion.
import test from "node:test";
import assert from "node:assert/strict";
import { extractAskUserPayload } from "../core/turn/ask-user-card";
import { extractMessageSegments } from "../core/turn/message-segments";
import type { StreamEvent } from "../features/chat/model/protocol";
import { askUserCard, event, resolved } from "./helpers/ask-user-segments-support";

/* ---------------- streaming previews (``ask_user_draft``) ---------------- */

const draft = (
  callId: string | null,
  payload: Record<string, unknown>,
): StreamEvent =>
  event("progress", {
    trace_kind: "ask_user_draft",
    tool_name: "ask_user",
    ...(callId === null ? {} : { draft_call_id: callId }),
    ask_user_draft: payload,
  });

test("an intro-only draft already puts a read-only card in the thread", () => {
  const segments = extractMessageSegments(
    [draft("call-1", { intro: "Which path?", questions: [] })],
    "",
    { streaming: true },
  );

  assert.equal(segments.length, 1);
  assert.ok(segments[0].kind === "ask_user");
  if (segments[0].kind !== "ask_user") return;
  assert.equal(segments[0].data.streaming, true);
  assert.equal(segments[0].data.payload.intro, "Which path?");
  assert.deepEqual(segments[0].data.payload.questions, []);
});

test("successive drafts grow one card instead of stacking new ones", () => {
  const segments = extractMessageSegments(
    [
      draft("call-1", { intro: "Which path?", questions: [] }),
      draft("call-1", {
        intro: "Which path?",
        questions: [{ id: "q1", prompt: "Which one?", options: [] }],
      }),
      draft("call-1", {
        intro: "Which path?",
        questions: [
          { id: "q1", prompt: "Which one?", options: [{ label: "A" }] },
        ],
      }),
    ],
    "",
    { streaming: true },
  );

  assert.equal(segments.length, 1);
  if (segments[0].kind !== "ask_user") return assert.fail("expected a card");
  assert.equal(segments[0].data.payload.questions[0].options.length, 1);
});

test("the dispatched result promotes the preview in place, keeping its key", () => {
  const events = [
    draft("call-1", { intro: "Which path?", questions: [] }),
    // Responses-API calls are dispatched under "<call id>|<item id>".
    askUserCard("call-1|item-9"),
  ];
  const streamed = extractMessageSegments(events.slice(0, 1), "", {
    streaming: true,
  });
  const promoted = extractMessageSegments(events, "", { streaming: true });

  assert.equal(promoted.length, 1);
  if (promoted[0].kind !== "ask_user") return assert.fail("expected a card");
  assert.equal(promoted[0].data.streaming, undefined);
  assert.equal(promoted[0].toolCallId, "call-1|item-9");
  assert.equal(promoted[0].data.payload.questions.length, 1);
  // Same React key across the swap: the card must not remount and lose the
  // option the user may already have picked.
  assert.equal(promoted[0].key, streamed[0].key);
});

test("a promoted card still resolves from its answer event", () => {
  const segments = extractMessageSegments(
    [
      draft("call-1", { intro: "Which path?", questions: [] }),
      askUserCard("call-1|item-9"),
      resolved("call-1|item-9"),
    ],
    "",
    { streaming: true },
  );

  assert.equal(segments.length, 1);
  if (segments[0].kind !== "ask_user") return assert.fail("expected a card");
  assert.equal(segments[0].data.resolved, true);
  assert.deepEqual(segments[0].data.answers, [{ questionId: "q1", text: "B" }]);
});

test("a preview that never became a call is dropped once the turn settles", () => {
  const events = [
    event(
      "content",
      { call_id: "round-1", call_kind: "agent_loop_round" },
      "here is the question",
    ),
    draft("call-1", { intro: "Which path?", questions: [] }),
  ];

  assert.deepEqual(
    extractMessageSegments(events, "", { streaming: true }).map((s) => s.kind),
    ["text", "ask_user"],
  );
  assert.deepEqual(
    extractMessageSegments(events, "", { streaming: false }).map((s) => s.kind),
    ["text"],
  );
});

test("dropping a settled preview does not shift another card's text offset", () => {
  const intro = "First half.\n\n";
  const reply = "Second half.";
  const segments = extractMessageSegments(
    [
      draft("call-2", { intro: "never dispatched", questions: [] }),
      askUserCard("call-1"),
      event("progress", {
        ask_user_resolved: true,
        ask_user_tool_call_id: "call-1",
        assistant_content_offset: intro.length,
      }),
    ],
    intro + reply,
    { streaming: false },
  );

  assert.deepEqual(
    segments.map((segment) => segment.kind),
    ["text", "ask_user", "text"],
  );
  assert.equal(segments[0].kind === "text" && segments[0].text, intro);
  assert.equal(segments[2].kind === "text" && segments[2].text, reply);
});

test("a preview without a call id is still promoted by the result", () => {
  const segments = extractMessageSegments(
    [
      draft(null, { intro: "Which path?", questions: [] }),
      askUserCard("call-1"),
    ],
    "",
    { streaming: true },
  );

  assert.equal(segments.length, 1);
  if (segments[0].kind !== "ask_user") return assert.fail("expected a card");
  assert.equal(segments[0].data.streaming, undefined);
});

test("extractAskUserPayload reports a draft as streaming, then the real call", () => {
  const events = [draft("call-1", { intro: "Which path?", questions: [] })];
  const draftOnly = extractAskUserPayload(events, { streaming: true });
  assert.equal(draftOnly?.streaming, true);
  assert.equal(draftOnly?.resolved, false);

  // Once the turn has settled, a preview nobody can answer is not offered.
  assert.equal(extractAskUserPayload(events), null);

  const dispatched = extractAskUserPayload(
    [...events, askUserCard("call-1|item-9")],
    { streaming: true },
  );
  assert.equal(dispatched?.streaming, false);
  assert.equal(dispatched?.payload.questions.length, 1);
});
