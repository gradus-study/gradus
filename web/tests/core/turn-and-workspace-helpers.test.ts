// MIT-licensed project file (not derived from DeepTutor sources).
// Direct tests for IDs, legacy files, request scope, cached reads, and answer metadata.
import assert from "node:assert/strict";
import test from "node:test";

import { answererOf, parseAnswerBy } from "../../core/turn/answerer";
import { readClientCache, withClientCache, invalidateClientCache } from "../../core/client-cache";
import { inlineFile, inlineText } from "../../core/turn/inline-files";
import { formulaCopyText } from "../../core/answer/formula-text";
import { toolResultMetadata, toolResultPayload, toolResultScope } from "../../core/turn/tool-event";
import { activeWorkspaceId, scopedUrl, workspaceIdOf } from "../../core/workspace";
import { randomUuid } from "../../core/random-uuid";
import { combineUsage, cumulativeMessageUsage, messageUsage } from "../../core/turn/usage-summary";

test("UUID generation prefers the platform UUID and keeps fallback UUID bits valid", () => {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  const originalRandom = Math.random;
  try {
    Object.defineProperty(globalThis, "crypto", {
      configurable: true,
      value: { randomUUID: () => "platform-id" },
    });
    assert.equal(randomUuid(), "platform-id");
    Object.defineProperty(globalThis, "crypto", {
      configurable: true,
      value: { getRandomValues: (bytes: Uint8Array) => bytes.fill(0xff) },
    });
    assert.equal(randomUuid(), "ffffffff-ffff-4fff-bfff-ffffffffffff");
    Object.defineProperty(globalThis, "crypto", { configurable: true, value: {} });
    Math.random = () => 0.5;
    assert.equal(randomUuid(), "80808080-8080-4080-8080-808080808080");
  } finally {
    Math.random = originalRandom;
    if (descriptor) Object.defineProperty(globalThis, "crypto", descriptor);
    else Reflect.deleteProperty(globalThis, "crypto");
  }
});

test("legacy attachment bytes decode to the named file, while damaged bytes stay absent", () => {
  const file = inlineFile({
    filename: "notes.txt",
    mimeType: "text/plain",
    base64: "data:text/plain;base64,Y2FsbCBtZSBJc2htYWVs",
  });
  assert.ok(file instanceof File);
  assert.deepEqual([file.name, file.type, file.size], ["notes.txt", "text/plain", 15]);
  assert.equal(inlineFile({ base64: "%%%" }), null);
  assert.equal(inlineFile({ base64: "" }), null);
  assert.equal(inlineText("5pel5pys6Kqe"), "日本語");
  assert.equal(inlineText("%%"), "");
});

test("tool metadata uses the nested tool payload when available", () => {
  const event = { tool_metadata: { answer: "nested" }, answer: "outer" };
  assert.deepEqual(toolResultMetadata(event), { answer: "nested" });
  assert.deepEqual(toolResultScope(event), { answer: "nested" });
  assert.equal(toolResultPayload(event, "answer"), "nested");
  assert.equal(toolResultMetadata({ answer: "outer" }), null);
  assert.equal(toolResultPayload({ answer: "outer" }, "answer"), "outer");
  assert.equal(toolResultScope([]), null);
});

test("handed-off answer cards are found in live tags or a settled result", () => {
  assert.deepEqual(parseAnswerBy("subagent: geometry "), { kind: "subagent", id: "geometry" });
  assert.equal(parseAnswerBy("academic: geometry"), null);
  assert.equal(parseAnswerBy(null), null);
  assert.deepEqual(answererOf([{
    type: "content",
    metadata: { delegate_kind: "subagent", delegate_name: "Geometry" },
  } as never]), {
    kind: "subagent", id: "Geometry", name: "Geometry",
    emoji: undefined, color: undefined, agent: undefined,
  });
  assert.deepEqual(answererOf([{
    type: "result",
    metadata: { metadata: { answered_by: { kind: "subagent", id: "g", name: "Geometry" } } },
  } as never]), {
    kind: "subagent", id: "g", name: "Geometry",
    emoji: undefined, color: undefined, agent: undefined,
  });
  assert.equal(answererOf(undefined), undefined);
});

test("usage combines completed turns and ignores a result without a completion", () => {
  const one = { total_tokens: 12, cache_read_input_tokens: 3, cache_input_tokens: 4,
    ttft_seconds: 0.5, ttft_calls: 1, duration_seconds: 2, timed_completion_tokens: 8,
    generation_seconds: 2 };
  const two = { total_tokens: 8, cache_read_input_tokens: 0, cache_input_tokens: 0,
    ttft_seconds: 1, ttft_calls: 1, duration_seconds: 3, timed_completion_tokens: 12,
    generation_seconds: 3 };
  assert.deepEqual(
    [combineUsage([one, two]).total_tokens, combineUsage([one, two]).cache_hit_rate,
      combineUsage([one, two]).ttft_seconds, combineUsage([one, two]).tokens_per_second],
    [20, 0.75, 0.75, 4],
  );
  const events = [
    { type: "result", metadata: { metadata: { usage_summary: one } } },
    { type: "done", metadata: { usage_summary: two } },
    { type: "result", metadata: { metadata: { usage_summary: one } } },
  ] as never;
  assert.equal(messageUsage(events)?.total_tokens, 20);
  assert.deepEqual(cumulativeMessageUsage([
    { role: "user" },
    { role: "assistant", events },
    { role: "assistant" },
  ]).map((usage) => usage.total_tokens), [undefined, 20, 20]);
  assert.equal(messageUsage(undefined), null);
});

test("formula copying removes wrappers and displayed equation labels without changing TeX", () => {
  assert.equal(formulaCopyText(String.raw`\[\frac{x}{2} \tag*{A{1}}\]`), String.raw`\frac{x}{2}`);
  assert.equal(formulaCopyText(String.raw`x + \$`), String.raw`x + \$`);
  assert.equal(formulaCopyText(String.raw`x \tag{unfinished`), String.raw`x \tag{unfinished`);
});

test("workspace URLs retain their workspace and leave third-party addresses alone", () => {
  const original = globalThis.window;
  try {
    globalThis.window = Object.assign(new EventTarget(), {
      location: { origin: "https://study.invalid", search: "?dt_workspace=algebra" },
      localStorage: { getItem: () => null, setItem: () => undefined },
      sessionStorage: { getItem: () => null, setItem: () => undefined },
    }) as unknown as typeof globalThis.window;
    assert.equal(workspaceIdOf(new URLSearchParams("workspace=history")), "history");
    assert.equal(activeWorkspaceId(), "algebra");
    assert.equal(scopedUrl("/books?page=2#text"), "/books?page=2&dt_workspace=algebra#text");
    assert.equal(scopedUrl("https://other.invalid/book"), "https://other.invalid/book");
    assert.equal(scopedUrl("//cdn.invalid/book"), "//cdn.invalid/book");
    assert.equal(scopedUrl("relative"), "relative");
  } finally {
    if (original) globalThis.window = original;
    else Reflect.deleteProperty(globalThis, "window");
  }
});

test("client reads share an in-flight request, expire, and do not restore invalidated data", async () => {
  const original = globalThis.window;
  const originalNow = Date.now;
  try {
    globalThis.window = Object.assign(new EventTarget(), {
      location: { origin: "https://study.invalid", search: "?dt_workspace=cache-check" },
      localStorage: { getItem: () => null, setItem: () => undefined },
      sessionStorage: { getItem: () => null, setItem: () => undefined },
    }) as unknown as typeof globalThis.window;
    let now = 100;
    Date.now = () => now;
    let resolve!: (value: string) => void;
    let calls = 0;
    const first = withClientCache("student-list", () => {
      calls++;
      return new Promise<string>((done) => { resolve = done; });
    }, { ttlMs: 10 });
    const joined = withClientCache("student-list", async () => {
      calls++;
      return "wrong";
    });
    assert.equal(calls, 1);
    resolve("saved list");
    assert.deepEqual(await Promise.all([first, joined]), ["saved list", "saved list"]);
    assert.equal(readClientCache("student-list"), "saved list");
    now = 111;
    assert.equal(readClientCache("student-list"), undefined);
    let resolveStale!: (value: string) => void;
    const stale = withClientCache("student-list", () =>
      new Promise<string>((done) => { resolveStale = done; }));
    invalidateClientCache("student-");
    resolveStale("outdated");
    assert.equal(await stale, "outdated");
    assert.equal(readClientCache("student-list"), undefined);
    await assert.rejects(
      withClientCache("student-list", async () => { throw new Error("offline"); }),
      /offline/,
    );
    assert.equal(await withClientCache("student-list", async () => "fresh"), "fresh");
  } finally {
    Date.now = originalNow;
    if (original) globalThis.window = original;
    else Reflect.deleteProperty(globalThis, "window");
  }
});
