// MIT-licensed project file (not derived from DeepTutor sources).
// Markdown composer).

import type { Text } from "@codemirror/state";

import { isPlausibleMathBody } from "@/core/answer/latex-normalize";

/**
 * Where the maths is in a Markdown document.
 *
 * The composer renders formulas live, and the snippet engine, autofraction and
 * command completion all need to know whether the cursor is inside one. All
 * three agree with the preview because the "is this a formula?" call is the
 * renderer's: the `$` pair rules below mirror `escapeStrayDollars()` in
 * `lib/latex-normalize.ts` (same tightness test, same plausibility predicate,
 * same escape-then-keep-scanning recovery), and `$$` fences follow the shape
 * remark-math's `mathFlow` construct accepts.
 *
 * Deliberately out of scope: the delimiters the *renderer* rewrites before
 * parsing (`\(...\)`, `\[...\]`, bare LaTeX). The editor leaves those as typed
 * so the document string never changes under the cursor.
 */
export interface MathRange {
  /** Start of the construct, delimiters included. */
  from: number;
  /** End of the construct, delimiters included (exclusive). */
  to: number;
  /** First character of the formula body — just inside the opening delimiter. */
  contentFrom: number;
  /** End of the formula body — just before the closing delimiter. */
  contentTo: number;
  /** `$$` fences: rendered as a block. `$...$`: rendered inline. */
  display: boolean;
}

/** A fence that opens a code block; maths inside one is never maths. */
const CODE_FENCE_RE = /^ {0,3}(`{3,}|~{3,})/;
/** A line that is nothing but a display-math fence. */
const DISPLAY_FENCE_RE = /^ {0,3}\$\$\s*$/;

/**
 * All maths ranges in `doc`, in document order.
 *
 * Runs on every selection change and keystroke, so it walks lines once; the
 * lookahead for a display fence's closing line only happens when one opens.
 */
export function findMathRanges(doc: Text): MathRange[] {
  const ranges: MathRange[] = [];
  let index = 1;

  while (index <= doc.lines) {
    const line = doc.line(index);

    const codeFence = CODE_FENCE_RE.exec(line.text);
    if (codeFence) {
      index = skipCodeFence(doc, index, codeFence[1]) + 1;
      continue;
    }

    if (DISPLAY_FENCE_RE.test(line.text)) {
      const close = findDisplayFenceClose(doc, index + 1);
      if (close !== null) {
        const closeLine = doc.line(close);
        ranges.push({
          from: line.from,
          to: closeLine.to,
          contentFrom: line.to,
          contentTo: closeLine.from,
          display: true,
        });
        index = close + 1;
        continue;
      }
      // An unclosed fence is not maths to remark-math either; fall through and
      // scan the line normally so a half-typed `$$` never swallows the rest of
      // the document.
    }

    // Note: `$$formula$$` on one line is *inline* maths to remark-math (a
    // display block needs its fences on their own lines), so it is left to the
    // scanner below rather than treated as a block here.
    scanLineForInlineMath(line.text, line.from, ranges);
    index += 1;
  }

  return ranges;
}

/**
 * The formula containing `pos`, where "containing" means between the
 * delimiters — a cursor sitting just after the closing `$` is not inside it,
 * which is what makes a formula render as soon as the cursor leaves.
 */
export function mathRangeAt(
  ranges: readonly MathRange[],
  pos: number,
): MathRange | null {
  for (const range of ranges) {
    if (pos >= range.contentFrom && pos <= range.contentTo) return range;
  }
  return null;
}

/**
 * Whether an inline `$` before `pos` on the same line is still waiting for its
 * partner.
 *
 * `findMathRanges` only reports *complete* formulas. While a `$` pair is being
 * typed (or after its closing `$` was deleted) there is no range yet, but the
 * caret is still inside maths. The auto-pairing extension uses this for
 * brackets, where pairing inside a half-typed formula is expected; it uses
 * only `findMathRanges` for the `$` skip rule, so `$5 和 $10` keeps its
 * currency-like behaviour.
 *
 * Scans the line prefix with the same escape and code-span rules as
 * `scanLineForInlineMath`, so `\$` and `` `$x$` `` do not count.
 */
export function hasPendingMathDelimiter(doc: Text, pos: number): boolean {
  const line = doc.lineAt(pos);
  const text = doc.sliceString(line.from, pos);
  let open = false;
  let i = 0;

  while (i < text.length) {
    const char = text[i];

    if (char === "\\") {
      i += 2;
      continue;
    }

    if (char === "`") {
      const end = codeSpanEnd(text, i);
      if (end !== null) {
        i = end;
        continue;
      }
    }

    if (char === "$") {
      open = !open;
    }
    i += 1;
  }

  return open;
}

function scanLineForInlineMath(
  text: string,
  offset: number,
  ranges: MathRange[],
): void {
  let i = 0;

  while (i < text.length) {
    const char = text[i];

    // `\$` is a literal dollar sign: CommonMark's escape wins, exactly as it
    // does in remark-math (whose `previous` hook rejects escaped openers).
    if (char === "\\") {
      i += 2;
      continue;
    }

    if (char === "`") {
      const end = codeSpanEnd(text, i);
      if (end !== null) {
        i = end;
        continue;
      }
    }

    if (char !== "$") {
      i += 1;
      continue;
    }

    // `$$body$$` inside a line is inline math to remark-math with the extra
    // dollars consumed as part of the sequence; the renderer keeps such pairs
    // unconditionally, so no plausibility test applies here.
    if (text.startsWith("$$", i)) {
      const close = text.indexOf("$$", i + 2);
      if (close !== -1) {
        ranges.push({
          from: offset + i,
          to: offset + close + 2,
          contentFrom: offset + i + 2,
          contentTo: offset + close,
          display: false,
        });
        i = close + 2;
        continue;
      }
    }

    const close = text.indexOf("$", i + 1);
    if (close === -1) {
      i += 1;
      continue;
    }

    const body = text.slice(i + 1, close);
    const tight = !/^\s/.test(body) && !/\s$/.test(body);
    const allowFullwidthComma = body.includes("，") && !body.trimEnd().endsWith("，");

    if (isPlausibleMathBody(body, tight, allowFullwidthComma)) {
      ranges.push({
        from: offset + i,
        to: offset + close + 1,
        contentFrom: offset + i + 1,
        contentTo: offset + close,
        display: false,
      });
      i = close + 1;
      continue;
    }

    // Not a formula: this `$` is text, and the search continues one character
    // later — the same recovery `escapeStrayDollars` performs, so `$5 和 $10`
    // keeps both dollar signs.
    i += 1;
  }
}

/** Index of the line that closes a display fence opened at `start`, if any. */
function findDisplayFenceClose(doc: Text, start: number): number | null {
  for (let index = start; index <= doc.lines; index += 1) {
    if (DISPLAY_FENCE_RE.test(doc.line(index).text)) return index;
  }
  return null;
}

/** Index of the line that closes the code fence opened at `start`. */
function skipCodeFence(doc: Text, start: number, marker: string): number {
  for (let index = start + 1; index <= doc.lines; index += 1) {
    const match = CODE_FENCE_RE.exec(doc.line(index).text);
    if (
      match &&
      match[1][0] === marker[0] &&
      match[1].length >= marker.length
    ) {
      return index;
    }
  }
  return doc.lines;
}

/** End offset of the code span opening at `start`, or null when unclosed. */
function codeSpanEnd(text: string, start: number): number | null {
  let size = 0;
  while (text[start + size] === "`") size += 1;

  for (let i = start + size; i < text.length; ) {
    if (text[i] !== "`") {
      i += 1;
      continue;
    }
    let run = 0;
    while (text[i + run] === "`") run += 1;
    if (run === size) return i + run;
    i += run;
  }

  return null;
}
