"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import dynamic from "next/dynamic";

import type { MarkdownEditorProps } from "./MarkdownEditorImpl";

export type { MarkdownEditorProps };

/**
 * The Markdown editor, loaded on the client only.
 *
 * CodeMirror needs a DOM to measure, and `codemirror-live-markdown` reads KaTeX
 * off `window` when it renders a formula, so there is nothing useful to
 * server-render here. Consumers get `ssr: false` without having to remember it
 * — and because `next/dynamic` with `ssr: false` is only legal inside a client
 * component, import this from client code.
 *
 * The contract is deliberately narrow: the document is a plain Markdown
 * string, `onChange` receives `doc.toString()`, and nothing is converted on
 * the way in or out.
 */
const MarkdownEditor = dynamic<MarkdownEditorProps>(
  () => import("./MarkdownEditorImpl"),
  {
    ssr: false,
    loading: () => (
      <div
        className="h-[132px] animate-pulse rounded-xl border border-[var(--border)] bg-[var(--muted)]/40"
        aria-hidden="true"
      />
    ),
  },
);

export { MarkdownEditor };
export default MarkdownEditor;
