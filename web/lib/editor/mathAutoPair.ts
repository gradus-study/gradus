// MIT-licensed project file (not derived from DeepTutor sources).

import { Prec, type EditorState, type Extension } from "@codemirror/state";
import { EditorView, keymap } from "@codemirror/view";

import { imeCompositionField } from "./imeComposition";
import {
  findMathRanges,
  hasPendingMathDelimiter,
  mathRangeAt,
} from "./mathRanges";

/**
 * Bracket and dollar pairing for the Markdown editor.
 *
 * Two different scopes, on purpose:
 *
 * - `(` `[` `{` pair only inside a formula, and the matching closer is skipped
 *   when one already sits at the caret. Outside formulas brackets stay
 *   ordinary text: the composer is prose first, and auto-closing an English
 *   parenthesis is the kind of help that costs more than it gives.
 * - `$` is a formula delimiter, so it pairs everywhere: `$|$`, the second `$`
 *   turns that empty pair into a block formula, and a `$` typed just before an
 *   existing closing delimiter is consumed instead of duplicated.
 *
 * The caret's formula is decided by `findMathRanges` — the same scanner the
 * renderer's plausibility rules back — plus two editor-only conveniences: an
 * empty `$|$` pair (no body, so no range yet) and a pending `$` on the current
 * line. Both only affect brackets; the `$` skip rule needs a complete range so
 * a currency sequence like `$5 和 $10` keeps behaving like plain typing.
 *
 * Nothing fires for escaped characters (`\$`, `\(`, `\{`…), for full-width
 * `￥`, or while an IME composition is running: its candidate window owns those
 * keystrokes.
 */

const OPEN_TO_CLOSE: Record<string, string | undefined> = {
  "(": ")",
  "[": "]",
  "{": "}",
};

const CLOSERS = new Set(Object.values(OPEN_TO_CLOSE));

function isComposing(view: EditorView): boolean {
  return (
    view.composing || Boolean(view.state.field(imeCompositionField, false))
  );
}

function charBefore(state: EditorState, pos: number): string {
  return pos > 0 ? state.sliceDoc(pos - 1, pos) : "";
}

function charAt(state: EditorState, pos: number): string {
  return pos < state.doc.length ? state.sliceDoc(pos, pos + 1) : "";
}

/** Odd number of backslashes directly before `pos` — CommonMark escaped. */
function isEscaped(state: EditorState, pos: number): boolean {
  let run = 0;
  while (pos - run - 1 >= 0 && state.sliceDoc(pos - run - 1, pos - run) === "\\") {
    run += 1;
  }
  return run % 2 === 1;
}

/** A `$$` fence line of a display formula — not an empty inline pair. */
function isDisplayFenceLine(state: EditorState, pos: number): boolean {
  const line = state.doc.lineAt(pos);
  return findMathRanges(state.doc).some(
    (range) => range.display && (range.from === line.from || range.to === line.to),
  );
}

/**
 * Inside a formula by the editor's reading: a complete range, the middle of an
 * empty `$|$` pair, or after an unclosed `$` on this line.
 */
function insideFormula(state: EditorState, pos: number): boolean {
  const ranges = findMathRanges(state.doc);
  if (mathRangeAt(ranges, pos)) return true;
  if (charBefore(state, pos) === "$" && charAt(state, pos) === "$") return true;
  return hasPendingMathDelimiter(state.doc, pos);
}

/**
 * `$|$` with nothing around it to make the pair a formula. This is the pair
 * the `$` rule itself created, and a second `$` upgrades it to a block.
 */
function isBlankDollarPair(state: EditorState, pos: number): boolean {
  if (charBefore(state, pos) !== "$" || charAt(state, pos) !== "$") return false;
  if (isEscaped(state, pos - 1)) return false;
  if (isDisplayFenceLine(state, pos)) return false;
  const ranges = findMathRanges(state.doc);
  if (mathRangeAt(ranges, pos)) return false;
  return !ranges.some((range) => range.to === pos || range.from === pos);
}

/**
 * Turn the empty `$|$` pair into a display formula on its own lines:
 *
 * ```
 * $$
 * |
 * $$
 * ```
 */
function expandToBlockFormula(view: EditorView, pos: number): void {
  view.dispatch({
    changes: { from: pos - 1, to: pos + 1, insert: "$$\n\n$$" },
    // Just after the opening fence and its newline.
    selection: { anchor: pos + 2 },
    userEvent: "input.type",
  });
}

/** `$…$` around a selection. The caret lands after the closing delimiter. */
function wrapSelection(view: EditorView, from: number, to: number): void {
  const selected = view.state.sliceDoc(from, to);
  view.dispatch({
    changes: { from, to, insert: `$${selected}$` },
    selection: { anchor: from + selected.length + 2 },
    userEvent: "input.type",
  });
}

function handleTextInput(
  view: EditorView,
  from: number,
  to: number,
  text: string,
): boolean {
  if (isComposing(view)) return false;
  const state = view.state;
  if (isEscaped(state, from)) return false;

  if (text === "$") {
    if (from !== to) {
      wrapSelection(view, from, to);
      return true;
    }

    if (isBlankDollarPair(state, from)) {
      expandToBlockFormula(view, from);
      return true;
    }

    const ranges = findMathRanges(state.doc);
    const inside = mathRangeAt(ranges, from) !== null;
    const next = charAt(state, from);

    // A closing `$` of the formula (or an opening one right at the caret) is
    // consumed, so typing `$x$` does not leave `$x$$`.
    if (next === "$" && (inside || ranges.some((range) => range.from === from))) {
      view.dispatch({ selection: { anchor: from + 1 } });
      return true;
    }

    if (inside) {
      // Inside a formula there is no sensible pair; a single `$` closes it
      // early (the auto-inserted closer was deleted, or the body is broken).
      view.dispatch({
        changes: { from, insert: "$" },
        selection: { anchor: from + 1 },
        userEvent: "input.type",
      });
      return true;
    }

    view.dispatch({
      changes: { from, insert: "$$" },
      selection: { anchor: from + 1 },
      userEvent: "input.type",
    });
    return true;
  }

  const closer = OPEN_TO_CLOSE[text];
  const pairScope = closer !== undefined || CLOSERS.has(text);
  if (!pairScope) return false;
  if (!insideFormula(state, from)) return false;

  if (from !== to && closer) {
    const selected = state.sliceDoc(from, to);
    view.dispatch({
      changes: { from, to, insert: `${text}${selected}${closer}` },
      selection: { anchor: from + selected.length + 2 },
      userEvent: "input.type",
    });
    return true;
  }

  if (closer) {
    view.dispatch({
      changes: { from, insert: `${text}${closer}` },
      selection: { anchor: from + 1 },
      userEvent: "input.type",
    });
    return true;
  }

  if (from === to && charAt(state, from) === text) {
    view.dispatch({ selection: { anchor: from + 1 } });
    return true;
  }

  return false;
}

/**
 * Backspace inside an empty pair removes both characters, so `(|)` and `$|$`
 * do not leave a half pair behind. Only inside a formula: a literal `()` in
 * prose is the user's own text.
 */
export function deletePairedDelimiters(view: EditorView): boolean {
  if (isComposing(view)) return false;

  const state = view.state;
  const selection = state.selection.main;
  if (selection.from !== selection.to) return false;
  if (selection.from === 0 || selection.from >= state.doc.length) return false;

  const before = charBefore(state, selection.from);
  const after = charAt(state, selection.from);
  const isPair =
    (before === "(" && after === ")") ||
    (before === "[" && after === "]") ||
    (before === "{" && after === "}") ||
    (before === "$" && after === "$");
  if (!isPair) return false;
  if (before === "$" && isDisplayFenceLine(state, selection.from)) {
    // A display fence's opening/closing pair is not an empty inline formula.
    return false;
  }
  if (isEscaped(state, selection.from - 1)) return false;
  if (!insideFormula(state, selection.from)) return false;

  view.dispatch({
    changes: { from: selection.from - 1, to: selection.from + 1 },
    selection: { anchor: selection.from - 1 },
    userEvent: "delete.backward",
  });
  return true;
}

export const mathAutoPair: Extension = [
  Prec.high(
    EditorView.inputHandler.of((view, from, to, text) => {
      if (text.length !== 1) return false;
      return handleTextInput(view, from, to, text);
    }),
  ),
  Prec.high(keymap.of([{ key: "Backspace", run: deletePairedDelimiters }])),
];
