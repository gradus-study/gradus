import assert from "node:assert/strict";
import test from "node:test";

import { CitationResolver } from "../../core/answer/citation-targets";
import { sourcesOf } from "../../core/answer/sources";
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
    { n: 1, type: "rag", kb_name: "Maths", document_id: "doc-limits", file_name: "limits.pdf", page: 3 },
    { n: 2, type: "web", url: "https://example.org/limits" },
  ];
  const event = { type: "sources", content: "", source: "", stage: "", metadata: { sources } };
  const resolver = CitationResolver.fromEvents([event as unknown as StreamEvent]);

  const book = resolver.resolve("1");
  assert.equal(book?.kind === "book" && book.target.pageId, "3");
  assert.match(book!.href, /^\/learning\/reader\/kb1\.[\w-]+\.[\w-]+\.[\w-]+\?page=3$/);
  assert.deepEqual(resolver.resolve("2"), { kind: "web", href: "https://example.org/limits" });
  assert.equal(resolver.resolve("3"), null);
});

const cited = (...sources: unknown[]) => [
  { type: "sources", content: "", source: "", stage: "", metadata: { sources } },
] as unknown as StreamEvent[];

test("a mark in the text names a page of a book, a file or a web address", () => {
  const book = { type: "rag", kb_name: "account:kb:Maths", document_id: "doc-limits", file_name: "limits.pdf", page: "3" };
  const file = { filename: "notes.pdf", session_id: "s1", attachment_id: "a1" };
  const sources = sourcesOf(cited(
    { ...book, n: 1, file_name: "Limits", content: "A passage", score: 0.4 },
    { n: 2, type: "web", url: "https://example.org/limits", title: "Limits" },
    { n: 4, type: "rag", attachment: file, page: 2 },
    { n: 5, type: "rag", attachment: { ...file, missing: true } },
    // Nothing can open these.
    { ...book, n: 6, page: 0 }, { n: 7, type: "web", url: "file:///a" }, { n: 8, attachment: {} },
    { ...book, n: 9, kb_name: "account:kb:" },
  ));
  assert.deepEqual(sources["1"],
    { kind: "book", library: "Maths", document: "doc-limits", documentId: "doc-limits", page: 3, title: "Limits" });
  assert.deepEqual(sources["2"], { kind: "web", url: "https://example.org/limits" });
  assert.deepEqual(sources["4"], {
    kind: "file", page: 2, title: "notes.pdf",
    attachment: { kind: "file", sessionId: "s1", attachmentId: "a1", filename: "notes.pdf" },
  });
  assert.deepEqual(sources["5"], {
    kind: "file", page: 1, title: "notes.pdf", attachment: { kind: "deleted", filename: "notes.pdf" },
  });
  assert.deepEqual(Object.keys(sources).filter((mark) => /^\d+$/.test(mark)), ["1", "2", "4", "5"]);
  for (const mark of ["rag-1", "src-1", "code-1"]) assert.equal(sources[mark], sources["1"]);
  assert.deepEqual([sources["web-2"], sources["web-1"]], [sources["2"], undefined]);
  assert.deepEqual(sourcesOf(undefined), {});
});

test("ordinary Markdown gets formulas that the renderer reads", () => {
  assert.equal(processMarkdownContent("So \\(x^2\\) grows."), "So $x^2$ grows.");
  assert.equal(formulaCopyText("$$x^2 \\tag{1}$$"), "x^2");
});
