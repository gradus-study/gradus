// MIT-licensed project file (not derived from DeepTutor sources).
// Core presentation tests for one-shot preparation, directives, and character streaming.
import assert from "node:assert/strict";
import test from "node:test";

import { labelPlainText, labelTokens } from "../../core/answer/presentation/label";
import { normalizePresentationProse } from "../../core/answer/presentation/normalize";
import {
  IncrementalPresentationPreparer,
  parsePresentation,
  preparePresentation,
} from "../../core/answer/presentation/parse";
import { directiveRegistry } from "../../core/answer/presentation/registry";
import { nodeText, presentationId, presentationMode } from "../../core/answer/presentation/types";
import { presentationToMarkdown } from "../../core/answer/presentation/to-markdown";

test("mastery answers select the strict presentation format", () => {
  assert.equal(presentationMode("tm_mastery"), "tm.presentation.v2");
  assert.equal(presentationMode("tm_mastery", "academic"), undefined);
});

test("a strong presentation node serializes as Markdown emphasis", () => {
  assert.equal(nodeText({ type: "strong", children: [{ type: "text", value: "重点" }] }), "**重点**");
});

test("presentation ids encode Unicode scope without percent escapes", () => {
  assert.equal(presentationId("中", "cite", "1"), "presentation-4e2d-cite-1");
});

test("Chinese prose beside a formula gets display-safe punctuation", () => {
  assert.equal(normalizePresentationProse("中文 \\(x，y\\)"), "中文 $x,y$");
});

test("prepared mastery prose repairs Chinese emphasis before it is parsed", () => {
  assert.equal(preparePresentation("中文**，重点**继续", "zh", false), "中文 **，重点** 继续");
});

test("formula punctuation inside a code fence remains literal", () => {
  const input = "```ts\nconst text = '中文，x';\n```";
  assert.equal(normalizePresentationProse(input), input);
});

test("an unfinished citation directive stays opaque while streaming", () => {
  const input = '答案:cite[1]{loc="p. 3，**重点，**后';
  assert.equal(preparePresentation(input, "zh", true), input);
});

test("each streamed character settles to the same prepared answer as one-shot processing", () => {
  const source = [
    "中文**重点，结论**。",
    "",
    "公式 $x^2$ 与 $$",
    "a+b",
    "$$。",
    "",
    "```text",
    "price = $5",
    "```",
    "",
    "来源:cite[1]{loc=\"p. 3\"}",
  ].join("\n");
  const preparer = new IncrementalPresentationPreparer();
  let prefix = "";
  let actual = "";
  for (const character of Array.from(source)) {
    prefix += character;
    actual = preparer.prepare(prefix, "zh", true);
  }
  assert.equal(actual, preparePresentation(source, "zh", true));
  assert.equal(actual, [
    "中文**重点，结论**。",
    "",
    "公式 $x^2$ 与 ",
    "",
    "$$",
    "a+b",
    "$$",
    "",
    "。",
    "",
    "```text",
    "price = $5",
    "```",
    "",
    "来源:cite[1]{loc=\"p. 3\"}",
  ].join("\n"));
});

test("presentation equations and citations remain distinct parsed nodes", () => {
  const tree = parsePresentation(preparePresentation(":cite[2]{loc=\"p. 4\"}\n\n$$x^2$$"));
  const types: string[] = [];
  const visit = (node: typeof tree) => {
    types.push(node.type);
    node.children?.forEach((child) => visit(child as typeof tree));
  };
  visit(tree);
  assert.ok(types.includes("textDirective"));
  assert.ok(types.includes("math"));
});

test("citation directive conversion preserves its locator in copied Markdown", () => {
  assert.equal(presentationToMarkdown(":cite[2]{loc=\"p. 4\"}"), "[2, p. 4]");
});

test("a figure without required attributes is not accepted by the registry", () => {
  assert.equal(directiveRegistry.figure.valid({ n: "1", src: "/synthetic.svg" }, "caption"), false);
});

test("directive labels expose emphasis as plain text when copied", () => {
  assert.equal(labelPlainText("**重点** $x^2$ `code`"), "重点 $x^2$ code");
});

test("a full-width comma inside a label's formula becomes a mathematical comma", () => {
  assert.equal(labelPlainText("点 $(x，y)$，重点"), "点 $(x,y)$，重点");
});

test("a citation numbered zero is not a citation", () => {
  assert.equal(directiveRegistry.cite.valid({}, "0"), false);
  assert.equal(directiveRegistry.cite.valid({}, "1, 2"), true);
});

test("directive labels keep a formula as a math token", () => {
  assert.deepEqual(labelTokens("面积 $x^2$"), [
    { kind: "text", value: "面积 " },
    { kind: "math", value: "x^2" },
  ]);
});
