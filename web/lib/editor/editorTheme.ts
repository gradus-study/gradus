// MIT-licensed project file (not derived from DeepTutor sources).

import { EditorView } from "@codemirror/view";

import type { MarkdownEditorVariant } from "./editorTypes";

/**
 * The editor's colours, from the app's semantic tokens.
 *
 * `codemirror-live-markdown`'s own theme writes colours as
 * `hsl(var(--primary, …))`, which expects a bare channel triple; our tokens are
 * hex values, so every one of those declarations is invalid CSS and silently
 * dropped. It still ships the *mechanics* we need (the mark-hiding transitions
 * on `.cm-formatting-inline` / `.cm-formatting-block`), so it stays in the
 * extension list and this module overrides the colours on top of it. Theme
 * modules apply in extension order, so this one wins.
 */
export const editorThemeOverrides = EditorView.theme({
  "&": {
    backgroundColor: "transparent",
    color: "var(--foreground)",
    fontSize: "14.5px",
    height: "100%",
  },
  "&.cm-focused": {
    outline: "none",
  },
  ".cm-scroller": {
    fontFamily: "var(--font-sans)",
    lineHeight: "1.7",
  },
  ".cm-content": {
    padding: "10px 0",
    caretColor: "var(--primary)",
    fontFamily: "inherit",
  },
  ".cm-line": {
    padding: "0 12px",
  },
  ".cm-placeholder": {
    color: "var(--muted-foreground)",
  },
  ".cm-selectionBackground, &.cm-focused .cm-selectionBackground": {
    backgroundColor: "color-mix(in srgb, var(--primary) 22%, transparent) !important",
  },
  ".cm-cursor, .cm-dropCursor": {
    borderLeftColor: "var(--primary)",
  },

  // Formulas
  ".cm-md-math-inline": {
    padding: "0 1px",
  },
  ".cm-md-math-block": {
    padding: "4px 12px",
    overflowX: "auto",
  },
  ".cm-md-math-block .katex-display": {
    margin: "0.25em 0",
  },
  ".cm-md-math-source, .cm-math-source, .cm-math-source-block": {
    fontFamily: "var(--font-mono)",
    color: "var(--muted-foreground)",
  },

  // Element-level marker reveal (see lib/editor/livePreviewExtras): when the
  // caret is inside an inline element, our extra decoration marks every mark
  // of it visible. CodeMirror nests equal-range marks, so the library's own
  // hidden span can sit inside ours (or around it); both cases have to expand.
  ".cm-formatting-inline-visible .cm-formatting-inline": {
    maxWidth: "none",
    opacity: "1",
    transform: "none",
    pointerEvents: "auto",
  },
  ".cm-formatting-inline:has(.cm-formatting-inline-visible)": {
    maxWidth: "none",
    opacity: "1",
    transform: "none",
    pointerEvents: "auto",
  },

  // Block symbols (see lib/editor/livePreviewExtras): with the typed marker
  // hidden, quote and list lines still need a visible equivalent.
  ".cm-line.cm-md-list-line": {
    position: "relative",
    paddingLeft: "1.5em",
  },
  ".cm-line.cm-md-list-line::before": {
    content: "attr(data-md-mark)",
    position: "absolute",
    left: "0.15em",
    color: "var(--muted-foreground)",
  },
  ".cm-line.cm-md-quote-line": {
    borderLeft: "3px solid color-mix(in srgb, var(--primary) 35%, var(--border))",
    paddingLeft: "10px",
  },

  // Snippet tabstops (see lib/editor/latexSuite)
  ".cm-latex-tabstop": {
    backgroundColor: "color-mix(in srgb, var(--primary) 14%, transparent)",
    borderRadius: "2px",
  },
  ".cm-latex-tabstop-empty": {
    display: "inline-block",
    width: "0",
    height: "1.1em",
    verticalAlign: "text-top",
    borderLeft: "1.5px dotted var(--muted-foreground)",
    margin: "0 -0.75px -0.6em",
  },

  // `\` completion popup — the same surface as the app's menus (popover
  // background, hairline border, large radius, large shadow) so the editor
  // does not grow a second visual language. Every value is a semantic token,
  // so the dark palettes switch with the rest of the app.
  ".cm-tooltip": {
    backgroundColor: "var(--popover)",
    color: "var(--popover-foreground)",
    border: "1px solid var(--border)",
    borderRadius: "var(--radius-xl)",
    boxShadow: "var(--shadow-lg)",
    overflow: "hidden",
    padding: "6px",
    fontFamily: "var(--font-sans)",
  },
  ".cm-tooltip.cm-tooltip-autocomplete": {
    maxWidth: "min(360px, 92vw)",
  },
  ".cm-tooltip.cm-tooltip-autocomplete > ul": {
    fontFamily: "var(--font-mono)",
    fontSize: "13px",
    minWidth: "240px",
    maxHeight: "16em",
    padding: "0",
    margin: "0",
  },
  ".cm-tooltip.cm-tooltip-autocomplete > ul > li": {
    display: "flex",
    alignItems: "center",
    minHeight: "30px",
    padding: "5px 8px",
    borderRadius: "var(--radius-md)",
    lineHeight: "1.4",
  },
  ".cm-tooltip.cm-tooltip-autocomplete > ul > li[aria-selected]": {
    backgroundColor: "var(--accent)",
    color: "var(--accent-foreground)",
  },
  ".cm-completionLabel": {
    minWidth: "0",
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
  },
  ".cm-completionDetail": {
    fontFamily: "var(--font-sans)",
    fontSize: "12px",
    color: "var(--muted-foreground)",
    fontStyle: "normal",
    flexShrink: "0",
    marginLeft: "1em",
  },
});

/**
 * Per-variant geometry. The composer sits inside the chat surface, so it
 * carries no frame of its own and matches the textarea it replaced. The panel
 * is the framed, full-height editor.
 */
export const editorVariantTheme: Record<MarkdownEditorVariant, ReturnType<typeof EditorView.theme>> = {
  composer: EditorView.theme({
    "&": {
      height: "100%",
      fontSize: "16px",
    },
    ".cm-scroller": {
      lineHeight: "1.7",
      overflowY: "auto",
    },
    ".cm-content": {
      padding: "0",
    },
    // The lead strip only covers the first line; matching the old textarea's
    // `text-indent` means later logical lines still start at the left edge.
    ".cm-line": { padding: "0" },
    ".cm-line:first-child": { textIndent: "var(--composer-indent, 0px)" },
  }),
  panel: EditorView.theme({
    "&": {
      height: "100%",
      fontSize: "14.5px",
    },
    ".cm-scroller": {
      lineHeight: "1.7",
    },
  }),
};
