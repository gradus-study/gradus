// MIT-licensed project file (not derived from DeepTutor sources).

import { autocompletion, completionStatus } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { markdown } from "@codemirror/lang-markdown";
import { Prec, type Extension } from "@codemirror/state";
import { EditorView, keymap, placeholder } from "@codemirror/view";
import { Table } from "@lezer/markdown";
import {
  blockMathField,
  collapseOnSelectionFacet,
  editorTheme,
  livePreviewPlugin,
  markdownStylePlugin,
  mathPlugin,
  mouseSelectingField,
} from "codemirror-live-markdown";

import { isImeComposing } from "@/lib/composer-keyboard";

import { editorThemeOverrides, editorVariantTheme } from "./editorTheme";
import type { MarkdownEditorVariant } from "./editorTypes";
import { imeCompositionField, imeCompositionObserver } from "./imeComposition";
import { latexCompletionSource } from "./latexCompletion";
import { latexSuite } from "./latexSuite";
import { livePreviewExtras } from "./livePreviewExtras";
import { mathAutoPair } from "./mathAutoPair";
import { markdownMath } from "./markdownMath";

export type { MarkdownEditorVariant } from "./editorTypes";

export interface MarkdownEditorExtensionsOptions {
  variant: MarkdownEditorVariant;
  placeholder?: string;
  /** Composer only: Enter submits instead of inserting a newline. */
  onSubmit?: () => void;
  /**
   * Runs before CodeMirror's own keymap. Return true when the key was used;
   * returning false leaves Enter submission and the default bindings intact.
   */
  onKeyDown?: (event: KeyboardEvent, view: EditorView) => boolean;
}

/**
 * CodeMirror extensions for the Markdown editor.
 *
 * Order matters in two places: the live-preview set must follow the Markdown
 * language, and the theme overrides must follow the library's theme so our
 * token colours win.
 */
export function markdownEditorExtensions({
  variant,
  placeholder: placeholderText,
  onSubmit,
  onKeyDown,
}: MarkdownEditorExtensionsOptions): Extension[] {
  return [
    history(),
    markdown({ extensions: [Table] }),
    EditorView.lineWrapping,
    keymap.of([...defaultKeymap, ...historyKeymap]),
    autocompletion({
      override: [latexCompletionSource],
      activateOnTyping: true,
      closeOnBlur: true,
    }),
    ...(placeholderText ? [placeholder(placeholderText)] : []),
    imeCompositionField,
    imeCompositionObserver,
    ...(onSubmit || onKeyDown
      ? [editorKeyHandler({ variant, onSubmit, onKeyDown })]
      : []),

    // Live preview, identical in the composer and the panel: markers hide
    // outside the cursor's line/element, inline and block marks keep their
    // styling, the library's own maths forms render, and the mouse-drag flag
    // keeps a drag selection from flickering.
    collapseOnSelectionFacet.of(true),
    mouseSelectingField,
    livePreviewPlugin,
    markdownStylePlugin,
    mathPlugin,
    blockMathField,
    livePreviewExtras,
    markdownMath,

    ...latexSuite(),
    mathAutoPair,

    editorTheme,
    editorThemeOverrides,
    editorVariantTheme[variant],
  ];
}

/**
 * One highest-precedence key handler for both editor variants.
 *
 * - The surface's `onKeyDown` gets first refusal (popup navigation, the panel
 *   shortcut, the lead backspace).
 * - In the composer, Enter sends and Shift+Enter falls through to CodeMirror
 *   for a newline. While the `\` completion popup is open, Enter and Tab
 *   belong to autocompletion instead.
 * - The IME guard has to be here rather than in a keymap binding: a keymap
 *   command does not receive the event, and both `view.composing` and
 *   `event.isComposing` matter — some IMEs report only one of them.
 */
function editorKeyHandler({
  variant,
  onSubmit,
  onKeyDown,
}: {
  variant: MarkdownEditorVariant;
  onSubmit?: () => void;
  onKeyDown?: (event: KeyboardEvent, view: EditorView) => boolean;
}): Extension {
  return Prec.highest(EditorView.domEventHandlers({
    keydown(event, view) {
      // `view.composing` only turns true after the first composition change;
      // our field already knows the IME has started, which closes the window
      // where an IME-confirm Enter could be mistaken for a send.
      const composing =
        view.composing || Boolean(view.state.field(imeCompositionField, false));
      if (
        completionStatus(view.state) === "active" &&
        (event.key === "Enter" || event.key === "Tab")
      ) {
        return false;
      }
      if (onKeyDown?.(event, view)) return true;
      if (variant !== "composer" || !onSubmit) return false;
      if (event.key !== "Enter" || event.shiftKey) return false;
      if (isImeComposing(event, composing)) return false;

      event.preventDefault();
      onSubmit();
      return true;
    },
  }));
}
