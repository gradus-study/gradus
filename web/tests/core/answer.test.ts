import assert from "node:assert/strict";
import test from "node:test";

import { CitationResolver } from "../../core/answer/citation-targets";
import { formulaCopyText } from "../../core/answer/formula-text";
import { processMarkdownContent } from "../../core/answer/latex";
import { parsePresentation, preparePresentation } from "../../core/answer/presentation/parse";
import { nodeText, type PresentationNode } from "../../core/answer/presentation/types";
import type { StreamEvent } from "../../core/turn/protocol";

const find = (node: PresentationNode, type: string): PresentationNode | undefined =>
  node.type === type
    ? node
    : node.children?.map((child) => find(child, type)).find(Boolean);

test("an answer becomes a tree with its formula and its citation, without a browser", () => {
  const tree = parsePresentation(
    preparePresentation("The slope is $2x$:cite[1]{loc=\"p. 3\"}.", "en", false),
  );
  assert.equal(find(tree, "inlineMath")?.value, "2x");
  const cite = find(tree, "textDirective");
  assert.equal(cite?.name, "cite");
  assert.equal(nodeText(cite!), "1");
});

test("a citation leads to a page of a book or to a web address", () => {
  const sources = [
    { n: 1, type: "rag", kb_name: "Maths", document_key: "limits.pdf", page: 3 },
    { n: 2, type: "web", url: "https://example.org/limits" },
  ];
  const event = { type: "sources", content: "", source: "", stage: "", metadata: { sources } };
  const resolver = CitationResolver.fromEvents([event as unknown as StreamEvent]);

  const book = resolver.resolve("1");
  assert.equal(book?.kind === "book" && book.target.pageId, "3");
  assert.match(book!.href, /^\/learning\/reader\/kb1\.[\w-]+\.[\w-]+\?page=3$/);
  assert.deepEqual(resolver.resolve("2"), { kind: "web", href: "https://example.org/limits" });
  assert.equal(resolver.resolve("3"), null);
});

test("ordinary Markdown gets formulas that the renderer reads", () => {
  assert.equal(processMarkdownContent("So \\(x^2\\) grows."), "So $x^2$ grows.");
  assert.equal(formulaCopyText("$$x^2 \\tag{1}$$"), "x^2");
});
