// Modified by the Gradus project, 2026.
// Covers native turns, provider streams, context projection, and thinking filters.
import { test } from "node:test";
import assert from "node:assert/strict";
import { runNative } from "../src/native/session.js";
import type { EngineEvent, JsonRecord } from "../src/native/types.js";
import { complete } from "../src/providers/chat-completions.js";
import { Conversation } from "../src/context/conversation.js";
import { ThinkFilter } from "../src/providers/think-filter.js";
import { answer, frame, input, server } from "./native-engine-support.js";

test("native turn makes HTTP requests and maintains model history without Python model or context calls", async () => {
  const fixture = await server((_body, response) => answer(response));
  const events: EngineEvent[] = [],
    checkpoints: JsonRecord[] = [];
  try {
    const output = await runNative(
      input(fixture.endpoint),
      async (operation, args) => {
        if (operation === "event") {
          events.push(args.event as EngineEvent);
          return null;
        }
        if (operation === "checkpoint") {
          checkpoints.push(args.modelTurn as JsonRecord);
          return null;
        }
        throw new Error(`Unexpected Python port ${operation}`);
      },
      new AbortController().signal,
    );
    assert.equal(output.response, "Fixture answer");
    assert.equal(output.state.rounds, 1);
    assert.equal(output.legacyToolCalls, 0);
    assert.equal(fixture.requests.length, 1);
    assert.equal(
      events
        .filter((e) => e.type === "content")
        .map((e) => e.content)
        .join(""),
      output.response,
    );
    assert.equal(
      (checkpoints.at(-1)!.messages as JsonRecord[]).at(-1)!.role,
      "assistant",
    );
    assert.equal(output.contextBudget.counter, "character_estimate");
  } finally {
    await fixture.close();
  }
});

test("provider never retries a broken stream after visible output", async () => {
  const fixture = await server((_body, response) => {
    frame(response, { content: "partial" });
    response.end();
  });
  try {
    await assert.rejects(
      complete(
        input(fixture.endpoint).provider,
        [],
        [],
        null,
        new AbortController().signal,
        async () => {},
      ),
      /closed before completion/,
    );
    assert.equal(fixture.requests.length, 1);
  } finally {
    await fixture.close();
  }
});

test("cancellation interrupts a provider stream and cannot start another round", async () => {
  const fixture = await server((_body, response) => {
    frame(response, { content: "partial" });
  });
  const controller = new AbortController();
  try {
    await assert.rejects(
      complete(
        input(fixture.endpoint).provider,
        [],
        [],
        null,
        controller.signal,
        async () => {
          controller.abort(new Error("cancelled"));
        },
      ),
      /cancelled/,
    );
    assert.equal(fixture.requests.length, 1);
  } finally {
    await fixture.close();
  }
});

test("context projects images, snapshots and tool budgets without mutating durable messages", () => {
  const seed = input("http://fixture").seed;
  seed.history = [
    {
      role: "user",
      content: [
        { type: "image_url", image_url: { url: "data:image/png;base64,same" } },
      ],
      _context_snapshot: "old",
    },
  ];
  seed.user = {
    role: "user",
    content: [
      { type: "image_url", image_url: { url: "data:image/png;base64,same" } },
      { type: "text", text: "current" },
    ],
  };
  const conversation = new Conversation(seed),
    before = JSON.stringify(conversation.messages);
  const projected = conversation.project([]);
  assert.equal(JSON.stringify(conversation.messages), before);
  assert.match(JSON.stringify(projected.messages), /already supplied/);
  assert.match(JSON.stringify(projected.messages), /now empty/);
  assert.ok(!JSON.stringify(projected.messages).includes("_context_snapshot"));
  seed.contextWindow = 200;
  seed.user = { role: "user", content: "x".repeat(3000) };
  seed.history = [];
  assert.throws(() => new Conversation(seed).project([]), /exceeds/);
});

test("inline thinking filter handles split tags without exposing them as content", () => {
  const filter = new ThinkFilter();
  const parts = ["<thi", "nk>private</th", "ink>answer"].flatMap((text) =>
    filter.feed(text),
  );
  parts.push(...filter.feed("", true));
  assert.equal(
    parts
      .filter(([kind]) => kind === "content")
      .map(([, s]) => s)
      .join(""),
    "answer",
  );
  assert.equal(
    parts
      .filter(([kind]) => kind === "thinking")
      .map(([, s]) => s)
      .join(""),
    "private",
  );
});
