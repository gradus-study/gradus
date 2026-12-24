// Ported from obsidian-latex-suite (MIT).
//
// Source: https://github.com/artisticat1/obsidian-latex-suite
// Path:   src/features/tabout.ts
// Commit: 734110a4cee5ced5d253395ff2e31703a608eb21 (v1.14.5)
// Copyright (c) 2022 artisticat1 — see THIRD_PARTY_NOTICES.md.
// MIT-licensed project file (not derived from DeepTutor sources).
//
// Local changes: upstream walks the LaTeX grammar to find the next closing
// delimiter and handles multiline equations, `\left`/`\right`, matrices and
// error recovery; this port uses the plain text of the formula and its
// remark-math range, which is enough to jump past `)`, `]`, `}` and out of the
// closing `$`.

import { EditorSelection } from "@codemirror/state";
import type { EditorView } from "@codemirror/view";

import { findMathRanges, mathRangeAt } from "../mathRanges";

const OPENING_DELIMITERS = "([{";
const CLOSING_DELIMITERS = ")]}";

/** Tab past the char under the cursor, or out of the formula when at its end. */
export function tabout(view: EditorView): boolean {
  const selection = view.state.selection.main;
  if (!selection.empty) return false;

  const range = mathRangeAt(findMathRanges(view.state.doc), selection.from);
  if (!range) return false;

  const next = view.state.sliceDoc(selection.from, selection.from + 1);
  if (CLOSING_DELIMITERS.includes(next)) {
    view.dispatch({ selection: EditorSelection.cursor(selection.from + 1) });
    return true;
  }

  const rest = view.state.sliceDoc(selection.from, range.contentTo);
  if (rest.trim().length === 0) {
    view.dispatch({ selection: EditorSelection.cursor(range.to) });
    return true;
  }

  return false;
}

/** Shift-Tab: back over the opening delimiter just before the cursor. */
export function taboutBackwards(view: EditorView): boolean {
  const selection = view.state.selection.main;
  if (!selection.empty) return false;

  const range = mathRangeAt(findMathRanges(view.state.doc), selection.from);
  if (!range) return false;

  const previous = view.state.sliceDoc(selection.from - 1, selection.from);
  if (OPENING_DELIMITERS.includes(previous)) {
    view.dispatch({ selection: EditorSelection.cursor(selection.from - 1) });
    return true;
  }

  const before = view.state.sliceDoc(range.contentFrom, selection.from);
  if (before.trim().length === 0) {
    view.dispatch({ selection: EditorSelection.cursor(range.from) });
    return true;
  }

  return false;
}
