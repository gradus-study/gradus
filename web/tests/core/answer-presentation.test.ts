// MIT-licensed project file (not derived from DeepTutor sources).
// Independent presentation registry, normalization, export, and formula-repair behavior.
import assert from "node:assert/strict";
import test from "node:test";

import { mendDisplayMath } from "../../core/answer/broken-math";
import { normalizePresentationProse } from "../../core/answer/presentation/normalize";
import { remarkPresentation } from "../../core/answer/presentation/registry";
import { presentationToMarkdown } from "../../core/answer/presentation/to-markdown";
import type { PresentationNode } from "../../core/answer/presentation/types";
import { directiveRegistry } from "../../core/answer/presentation/registry";

test("directive registry checks required numbers, labels, sources, and status values", () => {
  assert.equal(directiveRegistry.cite.valid({}, "1, 2"), true);
  assert.equal(directiveRegistry.cite.valid({}, "0"), false);
  assert.equal(directiveRegistry.ref.valid({ kind: "exercise_bank" }, ""), true);
  assert.equal(directiveRegistry.ref.valid({ n: "2" }, ""), true);
  assert.equal(directiveRegistry.ref.valid({ n: "02" }, ""), false);
  assert.equal(directiveRegistry.figure.valid({ n: "1", label: "图", src: "/a.png" }, ""), true);
  assert.equal(directiveRegistry.figure.valid({ n: "1", src: "/a.png" }, ""), false);
  assert.equal(directiveRegistry.eqref.valid({}, ""), true);
  assert.equal(directiveRegistry.eqref.valid({ n: "0" }, ""), false);
  assert.equal(directiveRegistry.exercise.valid({ id: " " }, ""), false);
  assert.equal(directiveRegistry.viz.valid({ handle: "v1", status: "ready" }, ""), true);
  assert.equal(directiveRegistry.viz.valid({ handle: "v1", status: "queued" }, ""), false);
});

test("remark conversion retains valid directives, marks incomplete ones, and preserves literal source", () => {
  const tree: PresentationNode = {
    type: "root",
    children: [
      { type: "heading", depth: 5, children: [{ type: "text", value: "Section" }] },
      {
        type: "leafDirective", name: "figure", attributes: { n: "1", label: "Plot", src: "/plot" },
        children: [{ type: "text", value: "Plot" }],
      },
      {
        type: "leafDirective", name: "figure", attributes: { n: "0", src: "/plot" },
        position: { start: { line: 1, offset: 0 }, end: { line: 1, offset: 30 } },
      },
      { type: "listItem", checked: true, children: [{ type: "text", value: "Task" }] } as never,
      { type: "delete", value: "removed" },
      { type: "code", value: "x=1" },
    ],
  };
  remarkPresentation({ scope: "chapter", streaming: true })(tree, { value: "::figure[broken" });
  const [heading, valid, invalid, checkbox, deleted, code] = tree.children!;
  assert.equal(heading.depth, 4);
  assert.equal((valid.data?.hProperties as Record<string, unknown>)["data-presentation"], "figure");
  assert.equal((invalid.data?.hProperties as Record<string, unknown>)["data-presentation"], "literal");
  assert.equal((invalid.data?.hProperties as Record<string, unknown>)["data-source"], "::figure[broken");
  assert.equal("checked" in checkbox, false);
  assert.equal(deleted.data?.hName, "span");
  assert.deepEqual(code.data?.hProperties, { "data-block-code": true });
});

test("closed containers remain valid, while an unclosed fence is marked unknown", () => {
  const closed: PresentationNode = {
    type: "containerDirective", name: "table", children: [],
    position: { start: { line: 1, offset: 0 }, end: { line: 3, offset: 12 } },
  };
  const open: PresentationNode = {
    type: "containerDirective", name: "table", children: [],
    position: { start: { line: 1, offset: 0 }, end: { line: 2, offset: 8 } },
  };
  const tree: PresentationNode = { type: "root", children: [closed, open] };
  remarkPresentation({ scope: "s" })(tree, { value: ":::table\n:::\n:::table\nbody" });
  assert.equal((closed.data?.hProperties as Record<string, unknown>)["data-presentation"], "table");
  assert.equal((open.data?.hProperties as Record<string, unknown>)["data-presentation"], "unknown");
});

test("equation nodes retain their source and a stable number for later answer blocks", () => {
  const tree: PresentationNode = {
    type: "root",
    children: [
      { type: "math", value: "x^2 \\tag{12}" },
      { type: "inlineMath", value: "y+1" },
    ],
  };
  remarkPresentation({ scope: "section-2" })(tree);
  const [display, inline] = tree.children!;
  assert.equal(display.data?.hName, "div");
  assert.deepEqual(JSON.parse(
    (display.data?.hProperties as Record<string, string>)["data-attributes"],
  ), { display: "true", id: "presentation-73-65-63-74-69-6f-6e-2d-32-equation-12" });
  assert.equal(inline.data?.hName, "span");
  assert.equal((inline.data?.hProperties as Record<string, string>)["data-label"], "y+1");
});

test("copied Markdown retains citations, complete reference lists, figure labels, and TeX", () => {
  const source = [
    'Claim:cite[2,1]{loc="p. 4"}',
    "",
    ":::references[Sources]",
    '::ref[Geometry notes]{n="2"}',
    "::ref[Exercise bank]{kind=exercise_bank}",
    ":::",
    "",
    '::figure[Density on \\[0,1)]{n=1 src="/density.svg"}',
    "",
    "Formula $x^2$ stays intact.",
  ].join("\n");
  assert.equal(presentationToMarkdown(source), [
    "Claim[2, 1, p. 4]",
    "",
    "### Sources",
    "",
    "2. Geometry notes",
    "- Exercise bank",
    "",
    "![Density on \\[0,1)](/density.svg)",
    "",
    "Formula $x^2$ stays intact.",
  ].join("\n"));
  assert.equal(presentationToMarkdown("ordinary prose"), "ordinary prose");
});

test("copied tables keep every row, while generic empty containers keep their label", () => {
  assert.equal(
    presentationToMarkdown([
      ":::table[Results]",
      "| Step | Value |",
      "|---|---|",
      "| First | $x^2$ |",
      ":::",
      "",
      ":::code[Worked example]",
      ":::",
    ].join("\n")),
    [
      "**Results**",
      "",
      "| Step | Value |",
      "|---|---|",
      "| First | $x^2$ |",
      "",
      "**Worked example**",
    ].join("\n"),
  );
});

test("normalization repairs table shape and punctuation without changing code or unfinished fences", () => {
  const source = [
    "#Title",
    "| A | B |",
    "|---|",
    "| $x|y$ | cell |",
    "",
    "```text",
    "中文，literal",
  ].join("\n");
  assert.equal(normalizePresentationProse(source), [
    "# Title",
    "| A | B |",
    "|---|---|",
    "| $x\\vert y$ | cell |",
    "",
    "```text",
    "中文，literal",
  ].join("\n"));
  assert.equal(normalizePresentationProse("Inline \\(x，y\\)"), "Inline $x,y$");
});

test("normalization keeps text-mode punctuation, repairs display math, and leaves intervals alone", () => {
  assert.equal(
    normalizePresentationProse(String.raw`$$\text{中文，保留} + a，b$$`),
    "\n\n$$\n\\text{中文，保留} + a,b\n$$\n\n",
  );
  assert.equal(
    normalizePresentationProse(String.raw`结果 \[x^2=1\] 与区间 \[0,1)`),
    "结果\n\n$$\nx^2=1\n$$\n\n 与区间 \\[0,1)",
  );
});

test("broken display delimiters are repaired without rewriting code or a streaming tail", () => {
  assert.equal(
    mendDisplayMath("price `$5` and $$\nx^2\n\nnext"),
    "price `$5` and \\$\\$\nx^2\n\nnext",
  );
  assert.equal(mendDisplayMath("`$$not math$$`"), "`$$not math$$`");
  assert.equal(mendDisplayMath("text $$"), "text $$");
});

test("a formula without its end is closed after its last line, not inside a fraction or a row", () => {
  assert.equal(
    mendDisplayMath("$$\\frac{a\n+b}{2}\n\nNext words"),
    "$$\\frac{a\n+b}{2}$$\n\nNext words",
  );
  assert.equal(
    mendDisplayMath("$$a_1=1\\\\\nb=2\n\nNext words"),
    "$$a_1=1\\\\\nb=2$$\n\nNext words",
  );
});
