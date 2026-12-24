// Ported from obsidian-latex-suite (MIT).
//
// Source: https://github.com/artisticat1/obsidian-latex-suite
// Path:   src/features/autofraction.ts, src/utils/editor_utils.ts
//         (findMatchingBracket, getOpenBracket)
// Commit: 734110a4cee5ced5d253395ff2e31703a608eb21 (v1.14.5)
// Copyright (c) 2022 artisticat1 — see THIRD_PARTY_NOTICES.md.
// MIT-licensed project file (not derived from DeepTutor sources).
//
// Local changes: the equation bounds come from ./../mathRanges (our
// remark-math-compatible scanner) instead of Obsidian's syntax tree, and the
// replacement is built as a template with tabstops rather than a luasnip node
// tree. No excluded environments, no settings.

import type { EditorView } from "@codemirror/view";

import { findMathRanges, mathRangeAt } from "../mathRanges";
import { insertSnippet } from "./tabstops";
import type { SnippetExpansion, TabstopSpec } from "./types";

/** Characters a fraction numerator may not cross (`+-=\t` upstream). */
const BREAKING_CHARS = " $([{\n+-=\t";

/** `\alpha x` — a space after a Greek letter belongs to the numerator. */
const GREEK =
  "alpha|beta|gamma|Gamma|delta|Delta|epsilon|varepsilon|zeta|eta|theta|Theta|iota|kappa|lambda|Lambda|mu|nu|omicron|xi|Xi|pi|Pi|rho|sigma|Sigma|tau|upsilon|Upsilon|varphi|phi|Phi|chi|psi|Psi|omega|Omega";

const OPEN_BRACKETS: Record<string, string> = {
  ")": "(",
  "]": "[",
  "}": "{",
};

/**
 * Turn what was typed before the cursor into `\frac{…}{}` (or the selection
 * into the numerator) when `/` is pressed inside a formula.
 */
export function runAutoFraction(view: EditorView): boolean {
  const selection = view.state.selection.main;
  const range = mathRangeAt(findMathRanges(view.state.doc), selection.from);
  if (!range) return false;

  const equationStart = range.contentFrom;
  const to = selection.to;
  let start = equationStart;

  if (selection.from !== selection.to) {
    start = selection.from;
  } else {
    // Everything except spaces, breaking characters and operators is the
    // numerator — but brackets keep their contents together, and a space right
    // after a Greek letter (`\alpha x`) does too.
    const before = view.state
      .sliceDoc(equationStart, to)
      .replace(new RegExp(`(${GREEK}) ([^ ])`, "g"), "$1#$2");

    for (let i = before.length - 1; i >= 0; i -= 1) {
      const char = before.charAt(i);

      if (OPEN_BRACKETS[char]) {
        const open = OPEN_BRACKETS[char];
        const closing = findMatchingBracket(before, i, open, char, true);
        if (closing === null) return false;
        i = closing;
      }

      if (BREAKING_CHARS.includes(char)) {
        start = i + 1 + equationStart;
        break;
      }
    }
  }

  // Nothing to put in the numerator: let the `/` through as text.
  if (start === to) return false;

  let numerator = view.state.sliceDoc(start, to);
  if (numerator.startsWith("(") && numerator.endsWith(")")) {
    const closing = findMatchingBracket(numerator, 0, "(", ")", false);
    if (closing === numerator.length - 1) {
      numerator = numerator.slice(1, -1);
    }
  }

  insertSnippet(view, start, to, buildFraction(numerator));
  return true;
}

function buildFraction(numerator: string): SnippetExpansion {
  const tabstops: TabstopSpec[] = [];
  let insert = "\\frac{";

  // An empty numerator only happens for a selection of nothing; still give the
  // cursor somewhere to land.
  if (numerator === "") {
    tabstops.push({ index: [0], from: insert.length, to: insert.length });
  }
  insert += numerator;

  insert += "}{";
  tabstops.push({ index: [1], from: insert.length, to: insert.length });
  insert += "}";
  tabstops.push({ index: [2], from: insert.length, to: insert.length });

  return { insert, tabstops };
}

/**
 * Upstream's bracket matcher, unchanged apart from folding the `reverse`
 * helper in.
 */
function findMatchingBracket(
  text: string,
  start: number,
  openBracket: string,
  closeBracket: string,
  searchBackwards: boolean,
): number | null {
  if (searchBackwards) {
    const reversedIndex = findMatchingBracket(
      reverse(text),
      text.length - (start + closeBracket.length),
      reverse(closeBracket),
      reverse(openBracket),
      false,
    );
    if (reversedIndex === null) return null;
    return text.length - (reversedIndex + openBracket.length);
  }

  let brackets = 0;
  for (let i = start; i < text.length; i += 1) {
    if (text.startsWith(openBracket, i)) {
      brackets += 1;
    } else if (text.startsWith(closeBracket, i)) {
      brackets -= 1;
      if (brackets === 0) return i;
    }
  }

  return null;
}

function reverse(value: string): string {
  return Array.from(value).reverse().join("");
}
