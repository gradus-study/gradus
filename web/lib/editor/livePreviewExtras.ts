// MIT-licensed project file (not derived from DeepTutor sources).

import { syntaxTree } from "@codemirror/language";
import {
  StateField,
  type EditorState,
  type Extension,
  type Range,
} from "@codemirror/state";
import {
  Decoration,
  EditorView,
  type DecorationSet,
} from "@codemirror/view";

import {
  setImeComposition,
  transactionStartsComposing,
} from "./imeComposition";

/**
 * The pieces of Obsidian-style live preview the upstream
 * `codemirror-live-markdown` plugins do not cover, shared by both editor
 * variants:
 *
 * - Link syntax: `[`, `](`, the URL, its title and `)` disappear while the
 *   caret is outside the link, leaving `the link text` styled as a link. The
 *   upstream `linkPlugin` would replace the whole node with an anchor, which
 *   turns a click in the composer into a navigation; markers are safer.
 * - Block markers: upstream hides `#`, `>` and `-`/`1.` with a zero-width
 *   animation and gives headings their size, but leaves quote and list lines
 *   bare once the marker is gone. Re-emit the visible symbol (`•` / `1.`) and
 *   a quote rule as line decorations on inactive lines.
 * - Inline element scope: upstream decides each marker on its own, so with the
 *   caret inside `**粗体**` only the marker next to it shows. The preview is
 *   defined per element (cursor inside the element → source), so when the
 *   selection touches the parent, every mark of it gets the visible class.
 *
 * As with the maths decorations, an IME composition freezes the decisions
 * (the set is only mapped through the text changes): the candidate window must
 * not see the source markers expand or collapse underneath it.
 */

const hiddenFormatting = Decoration.mark({ class: "cm-formatting-inline" });
const visibleFormatting = Decoration.mark({
  class: "cm-formatting-inline cm-formatting-inline-visible",
});

const listLine = (symbol: string) =>
  Decoration.line({
    class: "cm-md-list-line",
    attributes: { "data-md-mark": symbol },
  });

const quoteLine = Decoration.line({ class: "cm-md-quote-line" });

/** Parents whose mark nodes belong to one inline element. */
const INLINE_PARENTS = new Set([
  "StrongEmphasis",
  "Emphasis",
  "Strikethrough",
  "InlineCode",
]);

function selectionTouches(state: EditorState, from: number, to: number): boolean {
  return state.selection.ranges.some(
    (range) => range.from <= to && range.to >= from,
  );
}

function activeLines(state: EditorState): Set<number> {
  const lines = new Set<number>();
  for (const range of state.selection.ranges) {
    const start = state.doc.lineAt(range.from).number;
    const end = state.doc.lineAt(range.to).number;
    for (let line = start; line <= end; line += 1) lines.add(line);
  }
  return lines;
}

function visibleListSymbol(mark: string): string {
  // Bullets are drawn as `•`; ordered markers (`1.`, `2)`) keep their digits.
  return /^\d+[.)]$/.test(mark) ? mark : "•";
}

function buildLivePreviewExtras(state: EditorState): DecorationSet {
  const decorations: Range<Decoration>[] = [];
  const active = activeLines(state);

  syntaxTree(state).iterate({
    enter: (node) => {
      if (
        node.name === "LinkMark" ||
        node.name === "URL" ||
        node.name === "LinkTitle"
      ) {
        const parent = node.node.parent;
        if (!parent || parent.name !== "Link") return;
        const mark = selectionTouches(state, parent.from, parent.to)
          ? visibleFormatting
          : hiddenFormatting;
        decorations.push(mark.range(node.from, node.to));
        return;
      }

      if (
        node.name === "EmphasisMark" ||
        node.name === "StrikethroughMark" ||
        node.name === "CodeMark"
      ) {
        const parent = node.node.parent;
        if (!parent || !INLINE_PARENTS.has(parent.name)) return;
        if (node.from >= node.to) return;
        if (!selectionTouches(state, parent.from, parent.to)) return;
        decorations.push(visibleFormatting.range(node.from, node.to));
        return;
      }

      if (node.name === "ListItem") {
        const line = state.doc.lineAt(node.from);
        if (active.has(line.number)) return;
        const mark = node.node.getChild("ListMark");
        const text = mark ? state.sliceDoc(mark.from, mark.to) : "-";
        decorations.push(listLine(visibleListSymbol(text)).range(line.from));
        return;
      }

      if (node.name === "Blockquote") {
        const line = state.doc.lineAt(node.from);
        if (active.has(line.number)) return;
        decorations.push(quoteLine.range(line.from));
      }
    },
  });

  return Decoration.set(decorations, true);
}

export const livePreviewExtrasField = StateField.define<DecorationSet>({
  create: (state) => buildLivePreviewExtras(state),
  update(decorations, transaction) {
    const compositionEnded = transaction.effects.some(
      (effect) => effect.is(setImeComposition) && effect.value === false,
    );
    if (compositionEnded) return buildLivePreviewExtras(transaction.state);
    if (transactionStartsComposing(transaction)) {
      // Keep the same visible/hidden decisions for the whole composition, but
      // track the text that arrives so the decoration ranges stay in place.
      return transaction.docChanged
        ? decorations.map(transaction.changes)
        : decorations;
    }
    if (
      transaction.docChanged ||
      transaction.selection ||
      transaction.reconfigured
    ) {
      return buildLivePreviewExtras(transaction.state);
    }
    return decorations;
  },
  provide: (field) => EditorView.decorations.from(field),
});

export const livePreviewExtras: Extension = livePreviewExtrasField;
