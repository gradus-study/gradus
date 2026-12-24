// MIT-licensed project file (not derived from DeepTutor sources).

import {
  StateField,
  type EditorState,
  type Extension,
  type Range,
} from "@codemirror/state";
import {
  Decoration,
  EditorView,
  WidgetType,
  type DecorationSet,
} from "@codemirror/view";
import { renderMath } from "codemirror-live-markdown";
import katex from "katex";

import {
  setImeComposition,
  transactionStartsComposing,
} from "./imeComposition";
import { findMathRanges, type MathRange } from "./mathRanges";

// `codemirror-live-markdown`'s `renderMath()` reads KaTeX off the global object
// instead of importing it, so the bundle hands it the copy we already ship.
// Left untyped as `unknown` on purpose: the library owns that contract.
const katexHost = typeof window !== "undefined" ? (window as Window & { katex?: unknown }) : null;
if (katexHost && !katexHost.katex) {
  katexHost.katex = katex;
}

/**
 * `$...$` and `$$...$$` rendering for the live-preview editor.
 *
 * `codemirror-live-markdown` ships `mathPlugin`, but its inline branch only
 * recognises a formula inside a code span (`` `$x$` ``) and its block branch
 * only a ` ```math ` fence — plain `$x^2$` in prose is left as source. The
 * renderer this composer feeds (`lib/latex.ts` + remark-math) treats `$x^2$`
 * as maths, so the editor has to as well. This plugin closes that gap while
 * reusing the library's KaTeX wrapper and its "show source while editing"
 * behaviour; `mathPlugin` and `blockMathField` still handle the two forms the
 * library does support.
 */

class MathWidget extends WidgetType {
  constructor(
    private readonly source: string,
    private readonly display: boolean,
  ) {
    super();
  }

  override eq(other: MathWidget): boolean {
    return other.source === this.source && other.display === this.display;
  }

  override toDOM(): HTMLElement {
    const element = document.createElement(this.display ? "div" : "span");
    element.className = this.display
      ? "cm-md-math-block"
      : "cm-md-math-inline";
    element.innerHTML = renderMath(this.source, this.display);
    return element;
  }

  /** Clicks land in the text, so the cursor can enter and reveal the source. */
  override ignoreEvent(): boolean {
    return false;
  }
}

const sourceMark = Decoration.mark({ class: "cm-md-math-source" });

/**
 * Whether this range should show its LaTeX source.
 *
 * Inline formulas reveal when the cursor is *between* the dollars: a cursor
 * sitting right after the closing `$` has left the formula, so it renders.
 * Display blocks reveal as soon as the cursor touches any part of them,
 * fences included — there is nothing else on a fence line to click into.
 */
function showsSource(state: EditorState, range: MathRange): boolean {
  return state.selection.ranges.some((selection) =>
    range.display
      ? selection.from <= range.to && selection.to >= range.from
      : selection.from <= range.contentTo && selection.to >= range.contentFrom,
  );
}

function buildMathDecorations(state: EditorState): DecorationSet {
  const decorations: Range<Decoration>[] = [];

  for (const range of findMathRanges(state.doc)) {
    if (showsSource(state, range)) {
      decorations.push(sourceMark.range(range.from, range.to));
      continue;
    }

    const source = state.doc.sliceString(range.contentFrom, range.contentTo).trim();
    decorations.push(
      Decoration.replace({
        widget: new MathWidget(source, range.display),
        block: range.display,
      }).range(range.from, range.to),
    );
  }

  return Decoration.set(decorations, true);
}

/**
 * Block decorations may only come from a state field, so inline and display
 * maths share one. The edit/rendered decision depends on the selection, which
 * is why a selection change rebuilds too.
 */
export const markdownMathField = StateField.define<DecorationSet>({
  create: (state) => buildMathDecorations(state),
  update(decorations, transaction) {
    const compositionEnded = transaction.effects.some(
      (effect) => effect.is(setImeComposition) && effect.value === false,
    );
    if (compositionEnded) return buildMathDecorations(transaction.state);
    // Composition text arrives in the document one candidate at a time. Do not
    // swap the widget under the IME while that happens; the next non-composing
    // update rebuilds.
    if (transactionStartsComposing(transaction)) return decorations;
    if (transaction.docChanged || transaction.selection || transaction.reconfigured) {
      return buildMathDecorations(transaction.state);
    }
    return decorations;
  },
  provide: (field) => EditorView.decorations.from(field),
});

/**
 * A rendered formula is a replacement widget, so a click inside it can only
 * resolve to the range's start or end — both outside the content, where the
 * formula would stay rendered and the source unreachable. Put the cursor just
 * inside the delimiter you clicked instead.
 */
const clickToEdit = EditorView.domEventHandlers({
  mousedown(event, view) {
    if (event.button !== 0) return false;

    const pos = view.posAtCoords({ x: event.clientX, y: event.clientY });
    if (pos === null) return false;

    const range = findMathRanges(view.state.doc).find(
      (candidate) => pos >= candidate.from && pos <= candidate.to,
    );
    if (!range || showsSource(view.state, range)) return false;
    if (pos !== range.from && pos !== range.to) return false;

    view.dispatch({
      selection: {
        anchor: pos === range.from ? range.contentFrom : range.contentTo,
      },
    });
    event.preventDefault();
    return true;
  },
});

export const markdownMath: Extension = [markdownMathField, clickToEdit];
