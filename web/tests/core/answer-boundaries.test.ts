// MIT-licensed project file (not derived from DeepTutor sources).
// Core answer tests for source numbering, destinations, formula copy, and streaming output.
import assert from "node:assert/strict";
import test from "node:test";

import { CitationResolver } from "../../core/answer/citation-targets";
import { extendAnswerText, finishAnswerText } from "../../core/answer/display-text";
import { formulaCopyText } from "../../core/answer/formula-text";
import { sourcesOf } from "../../core/answer/sources";
import type { StreamEvent } from "../../core/turn/protocol";

function event(rows: unknown[], seq = 1): StreamEvent {
  return {
    type: "sources",
    content: "",
    source: "synthetic",
    stage: "responding",
    turn_id: "turn-synthetic",
    seq,
    metadata: { sources: rows },
  } as unknown as StreamEvent;
}

test("a numbered web citation opens its exact safe web destination", () => {
  const resolver = CitationResolver.fromEvents([
    event([{ n: 7, type: "web", url: "https://example.invalid/lesson" }]),
  ]);
  assert.deepEqual(resolver.resolve("7"), {
    kind: "web",
    href: "https://example.invalid/lesson",
  });
});

test("a citation with no source stays unresolved", () => {
  const resolver = CitationResolver.fromEvents([
    event([{ n: 1, type: "web", url: "https://example.invalid/lesson" }]),
  ]);
  assert.equal(resolver.resolve("2"), null);
  assert.equal(resolver.resolve(" "), null);
});

test("repeated source events do not move later citation numbers", () => {
  const first = event([{ type: "web", url: "https://example.invalid/a" }], 1);
  const later = event([
    { type: "web", url: "https://example.invalid/a" },
    { type: "web", url: "https://example.invalid/b" },
  ], 2);
  const sources = sourcesOf([first, later]);
  assert.deepEqual(sources["1"], { kind: "web", url: "https://example.invalid/a" });
  assert.deepEqual(sources["2"], { kind: "web", url: "https://example.invalid/b" });
});

test("explicit source numbers win over event order and legacy positions", () => {
  const sources = sourcesOf([
    event([
      { type: "web", url: "https://example.invalid/legacy" },
      { n: 1, type: "web", url: "https://example.invalid/numbered" },
    ]),
  ]);
  assert.deepEqual(sources["1"], { kind: "web", url: "https://example.invalid/numbered" });
  assert.deepEqual(sources["2"], { kind: "web", url: "https://example.invalid/legacy" });
});

test("the first row keeps a repeated explicit citation number", () => {
  const sources = sourcesOf([
    event([
      { n: 4, type: "web", url: "https://example.invalid/first" },
      { n: 4, type: "web", url: "https://example.invalid/replayed" },
    ]),
  ]);
  assert.deepEqual(sources["4"], { kind: "web", url: "https://example.invalid/first" });
});

test("a legacy source skips an explicit number whose row cannot be opened", () => {
  const sources = sourcesOf([
    event([
      { n: 1, type: "rag", kb_name: "Synthetic", document_key: "missing.pdf", page: 0 },
      { type: "web", url: "https://example.invalid/legacy" },
    ]),
  ]);
  assert.equal(sources["1"], undefined);
  assert.deepEqual(sources["2"], { kind: "web", url: "https://example.invalid/legacy" });
});

test("a book citation click and link preview target the same page", () => {
  const resolver = CitationResolver.fromEvents([
    event([{
      n: 3,
      type: "rag",
      kb_name: "Synthetic library",
      document_key: "geometry.pdf",
      page: 8,
      file_name: "Geometry",
    }]),
  ]);
  const resolution = resolver.resolve("3");
  assert.equal(resolution?.kind, "book");
  if (resolution?.kind !== "book") return;
  assert.equal(resolution.target.pageId, "8");
  assert.equal(resolution.target.citedPageId, "8");
  assert.equal(resolution.target.label, "Geometry");
  assert.match(resolution.href, /page=8$/);
  assert.equal(resolver.bookTargets().get("3")?.pageId, "8");
});

test("copied formula text has no delimiters or equation number", () => {
  assert.equal(formulaCopyText("$$x^2 + 1 \\tag{12}$$"), "x^2 + 1");
});

test("copied formula keeps an escaped dollar that is part of the expression", () => {
  assert.equal(formulaCopyText("$5 + \\$"), "$5 + \\$");
});

test("character-by-character Chinese emphasis streaming settles to the final answer", () => {
  const raw = "中文**，重点**继续。\n公式 $x^2$。";
  const source = { language: "zh" };
  let complete = "";
  let shown = "";
  for (const character of Array.from(raw)) {
    complete += character;
    shown = extendAnswerText(shown, character, complete, source);
  }
  assert.equal(shown, "中文 **，重点** 继续。\n公式 $x^2$。");
  assert.equal(finishAnswerText(complete, source), shown);
});

test("a completed streamed Chinese line is repaired as soon as its newline arrives", () => {
  assert.equal(
    extendAnswerText("中文**，重点**", "\n", "中文**，重点**\n", { language: "zh" }),
    "中文 **，重点**\n",
  );
});

test("presentation answers retain each streamed character verbatim", () => {
  const raw = "中文**，重点** $x^2$";
  const source = { capability: "tm_mastery", language: "zh" };
  let complete = "";
  let shown = "";
  for (const character of Array.from(raw)) {
    complete += character;
    shown = extendAnswerText(shown, character, complete, source);
  }
  assert.equal(shown, raw);
  assert.equal(finishAnswerText(complete, source), raw);
});
